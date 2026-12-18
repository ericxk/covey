"""Safe O_NOFOLLOW reader, static scanner and single-document bundler for sandboxed ``contributes.panels`` assets.

Reads whitelisted static files under a plugin's ``panels/`` directory without following any symlink below the plugin root,
rejects path traversal, disallowed extensions, external URLs and dangerous browser APIs, inlines relative CSS/JS/small
images with script/style close-tag escaping, enforces the 512 KiB assembled bundle cap and returns ``{sha256, html}``.
Standard library only.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import stat
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

from covey.core import plugin_manifest as pm

_MAX_DIR_DEPTH = 16
_IMAGE_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
_BINARY_ASSET_MIMES: dict[str, str] = {
    **_IMAGE_MIMES,
    ".woff2": "font/woff2",
}
_ALLOWED_DATA_IMG_MIMES = frozenset(_IMAGE_MIMES.values())
_ALLOWED_DATA_CSS_MIMES = frozenset(_BINARY_ASSET_MIMES.values())
_TEXT_EXTS = frozenset({".html", ".js", ".css", ".svg", ".json"})

_FORBIDDEN_HTML_TAGS = frozenset({"iframe", "object", "embed", "base", "frame", "frameset", "applet"})
_FORBIDDEN_SVG_TAGS = _FORBIDDEN_HTML_TAGS | frozenset({"script", "foreignobject"})
_URL_ATTRS = frozenset({"src", "href", "action", "poster", "xlink:href", "srcset"})
_VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})

_EXTERNAL_PROTO_RE = re.compile(r"(?:https?|wss?|ftp|file)://|(?:javascript|vbscript)\s*:", re.I)
_SCHEME_PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_QUOTED_PROTO_REL_RE = re.compile(r"""['"`]//[A-Za-z0-9][A-Za-z0-9.-]*""")
_CSS_IMPORT_RE = re.compile(r"@import\b", re.I)
_CSS_EXPRESSION_RE = re.compile(r"\bexpression\s*\(", re.I)
_CSS_URL_RE = re.compile(r"""url\(\s*(?P<quote>['"]?)(?P<target>[^)'"]+)(?P=quote)\s*\)""", re.I)
_SCRIPT_CLOSE_RE = re.compile(r"</(script)", re.I)
_STYLE_CLOSE_RE = re.compile(r"</(style)", re.I)

_JS_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("eval()", re.compile(r"(?<![A-Za-z0-9_$.])eval\s*\(")),
    ("new Function()", re.compile(r"\bnew\s+Function\s*\(")),
    ("Function()", re.compile(r"(?<![A-Za-z0-9_$.])Function\s*\(")),
    ("window.open()", re.compile(r"(?:(?:\b(?:window|self|globalThis|top|parent)\s*\.\s*)|(?<![A-Za-z0-9_$.]))open\s*\(")),
    ("location", re.compile(r"\b(?:window|document|self|globalThis|top|parent)\s*\.\s*location\b|(?<![A-Za-z0-9_$.])location\b(?!\s*:)")),
    ("document.cookie", re.compile(r"\bdocument\s*\.\s*cookie\b")),
    ("window.top", re.compile(r"\b(?:window|self|globalThis)\s*\.\s*top\b|(?<![A-Za-z0-9_$.])top\s*\.\s*(?:location|postMessage|open|document)\b")),
    ("fetch()", re.compile(r"(?:(?:\b(?:window|self|globalThis)\s*\.\s*)|(?<![A-Za-z0-9_$.]))fetch\s*\(")),
    ("XMLHttpRequest", re.compile(r"\bXMLHttpRequest\b")),
    ("WebSocket", re.compile(r"\bWebSocket\b")),
    ("EventSource", re.compile(r"\bEventSource\b")),
    ("navigator.sendBeacon", re.compile(r"\bnavigator\s*\.\s*sendBeacon\b")),
    ("importScripts", re.compile(r"\bimportScripts\b")),
    ("dynamic import()", re.compile(r"(?<![A-Za-z0-9_$.])import\s*\(")),
)


class PanelBundleError(ValueError):
    """Raised when a panel static asset violates path, symlink, size, extension or sandbox policy."""


def escape_script_content(js_text: str) -> str:
    """Neutralize ``</script`` and ``<!--`` sequences so inlined JS cannot escape its ``<script>`` tag."""
    escaped = _SCRIPT_CLOSE_RE.sub(r"<\/\1", js_text)
    return escaped.replace("<!--", r"<\!--")


def escape_style_content(css_text: str) -> str:
    """Neutralize ``</style`` sequences so inlined CSS cannot close its ``<style>`` tag early."""
    return _STYLE_CLOSE_RE.sub(r"<\/\1", css_text)


def _normalize_clean_parts(rel_path: str, label: str) -> tuple[str, ...]:
    if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path or "\\" in rel_path:
        raise PanelBundleError(f"{label}路径非法: {rel_path!r}")
    if rel_path.startswith("/") or any(ch.isspace() for ch in rel_path):
        raise PanelBundleError(f"{label}只允许无空白的包内相对路径: {rel_path!r}")
    parts = tuple(rel_path.split("/"))
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise PanelBundleError(f"{label}禁止路径穿越、空段或隐藏节点: {rel_path!r}")
    if parts[0] != "panels":
        raise PanelBundleError(f"{label}必须位于 panels/ 目录下: {rel_path!r}")
    return parts


def resolve_panel_ref(base_file_rel: str, raw_ref: str, assets_dir: str) -> str:
    """Resolve a relative static reference from ``base_file_rel`` and ensure it stays within ``assets_dir``."""
    ref = str(raw_ref or "").strip()
    if not ref or "\x00" in ref or "\\" in ref or any(ch.isspace() for ch in ref):
        raise PanelBundleError(f"面板静态引用非法: {raw_ref!r}")
    if ref.startswith("//") or ref.startswith("/") or _SCHEME_PREFIX_RE.match(ref):
        raise PanelBundleError(f"面板禁止外链或绝对路径引用: {ref!r}")
    if "?" in ref or "#" in ref:
        raise PanelBundleError(f"面板静态资源引用不支持查询串或锚点: {ref!r}")

    assets_parts = _normalize_clean_parts(assets_dir, "面板资源目录")
    base_parts = _normalize_clean_parts(base_file_rel, "面板基准文件")
    stack = list(base_parts[:-1])
    for part in ref.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not stack:
                raise PanelBundleError(f"面板静态引用越出插件目录: {ref!r}")
            stack.pop()
            continue
        if part.startswith("."):
            raise PanelBundleError(f"面板静态引用禁止访问隐藏文件或目录: {ref!r}")
        stack.append(part)
    if not stack or stack[0] != "panels":
        raise PanelBundleError(f"面板静态引用越出 panels/ 目录: {ref!r}")
    resolved = PurePosixPath(*stack)
    assets_posix = PurePosixPath(*assets_parts)
    if resolved == assets_posix or not resolved.is_relative_to(assets_posix):
        raise PanelBundleError(f"面板静态引用越出 assets_dir ({assets_dir}) 边界: {ref!r}")
    return resolved.as_posix()


def _open_dir_nofollow(plugin_root: Path, dir_parts: tuple[str, ...]) -> int:
    try:
        base = plugin_root.resolve(strict=True)
    except OSError as exc:
        raise PanelBundleError(f"插件目录不存在: {plugin_root}") from exc
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in dir_parts:
            try:
                nxt = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                raise PanelBundleError(f"面板目录不存在或包含符号链接: {'/'.join(dir_parts)}（{name}）") from exc
            os.close(fd)
            fd = nxt
    except Exception:
        os.close(fd)
        raise
    return fd


def read_panel_file(
    plugin_root: Path,
    assets_dir: str,
    rel_path: str,
    max_bytes: int = pm.PANEL_MAX_FILE_BYTES,
) -> bytes:
    """Safely read one whitelisted regular file inside ``assets_dir`` using per-level ``O_NOFOLLOW``."""
    assets_parts = _normalize_clean_parts(assets_dir, "面板资源目录")
    file_parts = _normalize_clean_parts(rel_path, "面板静态文件")
    file_posix = PurePosixPath(*file_parts)
    assets_posix = PurePosixPath(*assets_parts)
    if file_posix == assets_posix or not file_posix.is_relative_to(assets_posix):
        raise PanelBundleError(f"静态文件不在面板 assets_dir ({assets_dir}) 内: {rel_path!r}")
    suffix = file_posix.suffix.lower()
    if suffix not in pm.PANEL_ALLOWED_EXTS:
        raise PanelBundleError(f"面板静态文件后缀不在白名单内（{suffix or '无后缀'}）: {rel_path}")

    dir_fd = _open_dir_nofollow(plugin_root, file_parts[:-1])
    try:
        try:
            leaf = os.open(file_parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        except OSError as exc:
            raise PanelBundleError(f"面板静态文件不存在或是符号链接: {rel_path}") from exc
    finally:
        os.close(dir_fd)

    try:
        info = os.fstat(leaf)
        if not stat.S_ISREG(info.st_mode):
            raise PanelBundleError(f"面板静态路径不是普通文件: {rel_path}")
        if info.st_size > max_bytes:
            raise PanelBundleError(
                f"面板静态文件 {rel_path} 体积 {info.st_size} B 超过单文件上限 {max_bytes} B"
            )
        with os.fdopen(leaf, "rb", closefd=False) as stream:
            data = stream.read(max_bytes + 1)
    finally:
        os.close(leaf)
    if len(data) > max_bytes:
        raise PanelBundleError(f"面板静态文件 {rel_path} 读取时超过单文件上限 {max_bytes} B")
    return data


def scan_panel_dir(plugin_root: Path, assets_dir: str) -> list[tuple[str, int]]:
    """Walk ``assets_dir`` strictly with ``O_NOFOLLOW`` and return ``[(rel_posix, size_bytes), ...]``."""
    assets_parts = _normalize_clean_parts(assets_dir, "面板资源目录")
    root_fd = _open_dir_nofollow(plugin_root, assets_parts)
    found: list[tuple[str, int]] = []
    total_bytes = 0

    def walk(dir_fd: int, prefix_parts: tuple[str, ...], depth: int) -> None:
        nonlocal total_bytes
        if depth > _MAX_DIR_DEPTH:
            raise PanelBundleError(f"面板静态目录嵌套过深（超过 {_MAX_DIR_DEPTH} 层）: {'/'.join(prefix_parts)}")
        for name in sorted(os.listdir(dir_fd)):
            rel_parts = (*prefix_parts, name)
            rel_posix = "/".join(rel_parts)
            if name.startswith("."):
                raise PanelBundleError(f"面板目录禁止包含隐藏文件或目录: {rel_posix}")
            try:
                info = os.lstat(name, dir_fd=dir_fd)
            except OSError as exc:
                raise PanelBundleError(f"无法读取面板节点状态: {rel_posix}") from exc
            if stat.S_ISLNK(info.st_mode):
                raise PanelBundleError(f"面板目录禁止包含符号链接: {rel_posix}")
            if stat.S_ISDIR(info.st_mode):
                try:
                    child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
                except OSError as exc:
                    raise PanelBundleError(f"无法安全打开面板子目录: {rel_posix}") from exc
                try:
                    walk(child_fd, rel_parts, depth + 1)
                finally:
                    os.close(child_fd)
                continue
            if not stat.S_ISREG(info.st_mode):
                raise PanelBundleError(f"面板目录包含非普通文件节点: {rel_posix}")
            suffix = PurePosixPath(name).suffix.lower()
            if suffix not in pm.PANEL_ALLOWED_EXTS:
                raise PanelBundleError(f"面板静态文件后缀不在白名单内（{suffix or '无后缀'}）: {rel_posix}")
            if info.st_size > pm.PANEL_MAX_FILE_BYTES:
                raise PanelBundleError(
                    f"面板静态文件 {rel_posix} 体积 {info.st_size} B 超过单文件上限 {pm.PANEL_MAX_FILE_BYTES} B"
                )
            found.append((rel_posix, info.st_size))
            if len(found) > pm.PANEL_MAX_FILES:
                raise PanelBundleError(
                    f"面板目录 {assets_dir} 文件数超过上限 {pm.PANEL_MAX_FILES}"
                )
            total_bytes += info.st_size
            if total_bytes > pm.PLUGIN_PANELS_MAX_TOTAL_BYTES:
                raise PanelBundleError(
                    f"面板目录 {assets_dir} 静态资源总体积超过插件上限 {pm.PLUGIN_PANELS_MAX_TOTAL_BYTES} B"
                )

    try:
        walk(root_fd, assets_parts, 0)
    finally:
        os.close(root_fd)
    return found


def _verify_binary_asset(rel_path: str, data: bytes) -> str:
    suffix = PurePosixPath(rel_path).suffix.lower()
    mime = _BINARY_ASSET_MIMES.get(suffix)
    if mime is None:
        raise PanelBundleError(f"不支持作为内联媒体资源的后缀: {rel_path}")
    if suffix == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise PanelBundleError(f"PNG 文件魔数校验失败: {rel_path}")
    if suffix in (".jpg", ".jpeg") and not data.startswith(b"\xff\xd8\xff"):
        raise PanelBundleError(f"JPEG 文件魔数校验失败: {rel_path}")
    if suffix == ".webp" and not (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        raise PanelBundleError(f"WEBP 文件魔数校验失败: {rel_path}")
    if suffix == ".woff2" and not data.startswith(b"wOF2"):
        raise PanelBundleError(f"WOFF2 字体魔数校验失败: {rel_path}")
    if suffix == ".svg":
        try:
            svg_text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PanelBundleError(f"SVG 文件不是合法 UTF-8 文本: {rel_path}") from exc
        issues = scan_panel_text(rel_path, svg_text, ".svg")
        if issues:
            raise PanelBundleError(issues[0])
    return mime


def _check_data_uri(raw: str, allowed_mimes: frozenset[str], label: str) -> None:
    lower = raw.lower()
    if not lower.startswith("data:"):
        raise PanelBundleError(f"{label}不是合法 data URI")
    header, sep, _ = raw[5:].partition(",")
    if not sep:
        raise PanelBundleError(f"{label}缺少 data URI 正文分隔符")
    mime = header.split(";", 1)[0].strip().lower()
    if mime not in allowed_mimes:
        raise PanelBundleError(f"{label}的 data URI MIME 类型不在白名单内: {mime!r}")
    if _EXTERNAL_PROTO_RE.search(raw):
        raise PanelBundleError(f"{label}的 data URI 包含禁止的外链协议")


def _scan_js_text(rel_path: str, text: str) -> list[str]:
    issues: list[str] = []
    if _EXTERNAL_PROTO_RE.search(text):
        issues.append(f"{rel_path}: 禁止外链 URL 或脚本协议")
    if _QUOTED_PROTO_REL_RE.search(text):
        issues.append(f"{rel_path}: 禁止协议相对外链（//host）")
    for label, pattern in _JS_FORBIDDEN_PATTERNS:
        if pattern.search(text):
            issues.append(f"{rel_path}: 禁止在沙箱面板中使用 {label}")
    return issues


def _scan_css_text(rel_path: str, text: str) -> list[str]:
    issues: list[str] = []
    if _CSS_IMPORT_RE.search(text):
        issues.append(f"{rel_path}: 禁止 CSS @import，请改用 HTML <link rel=\"stylesheet\"> 引用包内样式")
    if _CSS_EXPRESSION_RE.search(text):
        issues.append(f"{rel_path}: 禁止 CSS expression()")
    if _EXTERNAL_PROTO_RE.search(text):
        issues.append(f"{rel_path}: CSS 禁止包含外链 URL 或脚本协议")
    for match in _CSS_URL_RE.finditer(text):
        target = match.group("target").strip()
        if target.startswith("//"):
            issues.append(f"{rel_path}: CSS url() 禁止协议相对外链: {target!r}")
        elif target.lower().startswith("data:"):
            try:
                _check_data_uri(target, _ALLOWED_DATA_CSS_MIMES, f"{rel_path} CSS url()")
            except PanelBundleError as exc:
                issues.append(str(exc))
    return issues


class _MarkupScanner(HTMLParser):
    """Static tag/attribute/script/style scanner shared by HTML and SVG validation."""

    def __init__(self, rel_path: str, is_svg: bool) -> None:
        super().__init__(convert_charrefs=False)
        self.rel_path = rel_path
        self.is_svg = is_svg
        self.forbidden_tags = _FORBIDDEN_SVG_TAGS if is_svg else _FORBIDDEN_HTML_TAGS
        self.issues: list[str] = []
        self._block_tag: str | None = None
        self._block_buf: list[str] = []

    def _check_tag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in self.forbidden_tags:
            self.issues.append(f"{self.rel_path}: 禁止使用 <{low}> 标签")
            return
        for raw_name, raw_val in attrs:
            name = raw_name.lower()
            val = "" if raw_val is None else raw_val.strip()
            if name.startswith("on"):
                self.issues.append(f"{self.rel_path}: 禁止内联事件属性 {name}=")
            if low == "meta" and name == "http-equiv":
                self.issues.append(f"{self.rel_path}: 禁止插件自写 <meta http-equiv>（CSP 由宿主统一注入）")
            if name == "style" and val:
                self.issues.extend(_scan_css_text(self.rel_path, val))
            if name in _URL_ATTRS and val:
                if name == "href" and val.startswith("#"):
                    continue
                if _EXTERNAL_PROTO_RE.search(val) or val.startswith("//"):
                    self.issues.append(f"{self.rel_path}: 属性 {name} 禁止外链或脚本协议: {val!r}")
                elif val.lower().startswith("data:"):
                    allowed = _ALLOWED_DATA_IMG_MIMES
                    try:
                        _check_data_uri(val, allowed, f"{self.rel_path} 属性 {name}")
                    except PanelBundleError as exc:
                        self.issues.append(str(exc))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check_tag(tag, attrs)
        low = tag.lower()
        if not self.is_svg and low in ("script", "style"):
            has_src = any(k.lower() == "src" and v for k, v in attrs)
            if low == "style" or not has_src:
                self._block_tag = low
                self._block_buf = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check_tag(tag, attrs)

    def handle_data(self, data: str) -> None:
        if self._block_tag is not None:
            self._block_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if self._block_tag == low:
            body = "".join(self._block_buf)
            if low == "script":
                self.issues.extend(_scan_js_text(self.rel_path, body))
            elif low == "style":
                self.issues.extend(_scan_css_text(self.rel_path, body))
            self._block_tag = None
            self._block_buf = []


def scan_panel_text(rel_path: str, text: str, suffix: str) -> list[str]:
    """Scan a panel text asset (``.html``/``.js``/``.css``/``.svg``/``.json``) for forbidden URLs or APIs."""
    ext = suffix.lower()
    if ext == ".js":
        return _scan_js_text(rel_path, text)
    if ext == ".css":
        return _scan_css_text(rel_path, text)
    if ext == ".json":
        issues: list[str] = []
        try:
            json.loads(text)
        except ValueError as exc:
            issues.append(f"{rel_path}: JSON 解析失败（{exc}）")
        if _EXTERNAL_PROTO_RE.search(text):
            issues.append(f"{rel_path}: JSON 资源禁止包含外链 URL 或脚本协议")
        return issues
    if ext in (".html", ".svg"):
        scanner = _MarkupScanner(rel_path, is_svg=(ext == ".svg"))
        scanner.feed(text)
        scanner.close()
        if ext == ".svg" and _EXTERNAL_PROTO_RE.search(text):
            scanner.issues.append(f"{rel_path}: SVG 禁止包含外链 URL 或脚本协议")
        return scanner.issues
    return []


def _inline_css_urls(plugin_root: Path, assets_dir: str, css_rel_path: str, css_text: str) -> str:
    issues = _scan_css_text(css_rel_path, css_text)
    if issues:
        raise PanelBundleError(issues[0])

    def replace_url(match: re.Match[str]) -> str:
        target = match.group("target").strip()
        if target.lower().startswith("data:"):
            _check_data_uri(target, _ALLOWED_DATA_CSS_MIMES, f"{css_rel_path} CSS url()")
            return f'url("{target}")'
        resolved = resolve_panel_ref(css_rel_path, target, assets_dir)
        raw = read_panel_file(plugin_root, assets_dir, resolved)
        mime = _verify_binary_asset(resolved, raw)
        b64 = base64.b64encode(raw).decode("ascii")
        return f'url("data:{mime};base64,{b64}")'

    return _CSS_URL_RE.sub(replace_url, css_text)


def _format_attrs(attrs: list[tuple[str, str | None]]) -> str:
    parts: list[str] = []
    for name, val in attrs:
        if val is None:
            parts.append(f" {name}")
        else:
            parts.append(f' {name}="{html.escape(val, quote=True)}"')
    return "".join(parts)


class _PanelHtmlAssembler(HTMLParser):
    """Rewrite a panel entry HTML into a self-contained zero-external-origin HTML document."""

    def __init__(self, plugin_root: Path, assets_dir: str, entry_rel: str) -> None:
        super().__init__(convert_charrefs=False)
        self.plugin_root = plugin_root
        self.assets_dir = assets_dir
        self.entry_rel = entry_rel
        self.out: list[str] = []
        self._inline_tag: str | None = None
        self._inline_attrs: list[tuple[str, str | None]] = []
        self._inline_buf: list[str] = []
        self._skip_external_script = False

    def _validate_and_rewrite_attrs(self, tag: str, attrs: list[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
        rewritten: list[tuple[str, str | None]] = []
        for raw_name, raw_val in attrs:
            name = raw_name.lower()
            val = "" if raw_val is None else raw_val.strip()
            if name.startswith("on"):
                raise PanelBundleError(f"{self.entry_rel}: 禁止内联事件属性 {name}=")
            if tag == "meta" and name == "http-equiv":
                raise PanelBundleError(f"{self.entry_rel}: 禁止自写 <meta http-equiv>（CSP 由宿主锁死）")
            if name == "style" and val:
                inlined_style = _inline_css_urls(self.plugin_root, self.assets_dir, self.entry_rel, val)
                rewritten.append((raw_name, inlined_style))
                continue
            if name in _URL_ATTRS and val:
                if name == "href" and val.startswith("#"):
                    rewritten.append((raw_name, val))
                    continue
                if val.lower().startswith("data:"):
                    _check_data_uri(val, _ALLOWED_DATA_IMG_MIMES, f"{self.entry_rel} <{tag} {name}>")
                    rewritten.append((raw_name, val))
                    continue
                if _EXTERNAL_PROTO_RE.search(val) or val.startswith("//") or val.startswith("/"):
                    raise PanelBundleError(f"{self.entry_rel}: <{tag} {name}> 禁止外链或绝对路径: {val!r}")
                if tag == "img" and name == "src":
                    resolved = resolve_panel_ref(self.entry_rel, val, self.assets_dir)
                    raw = read_panel_file(self.plugin_root, self.assets_dir, resolved)
                    mime = _verify_binary_asset(resolved, raw)
                    b64 = base64.b64encode(raw).decode("ascii")
                    rewritten.append((raw_name, f"data:{mime};base64,{b64}"))
                    continue
                if tag == "link" and name == "href":
                    resolved = resolve_panel_ref(self.entry_rel, val, self.assets_dir)
                    raw = read_panel_file(self.plugin_root, self.assets_dir, resolved)
                    mime = _verify_binary_asset(resolved, raw)
                    b64 = base64.b64encode(raw).decode("ascii")
                    rewritten.append((raw_name, f"data:{mime};base64,{b64}"))
                    continue
                raise PanelBundleError(f"{self.entry_rel}: <{tag} {name}> 不支持的外部资源引用: {val!r}")
            rewritten.append((raw_name, raw_val))
        return rewritten

    def _handle_tag(self, tag: str, attrs: list[tuple[str, str | None]], self_closing: bool) -> None:
        low = tag.lower()
        if low in _FORBIDDEN_HTML_TAGS:
            raise PanelBundleError(f"{self.entry_rel}: 禁止使用 <{low}> 标签")
        attr_map = {k.lower(): ("" if v is None else v.strip()) for k, v in attrs}

        if low == "link":
            rel_tokens = set(attr_map.get("rel", "").lower().split())
            if "stylesheet" in rel_tokens:
                href = attr_map.get("href", "")
                if not href:
                    raise PanelBundleError(f"{self.entry_rel}: <link rel=\"stylesheet\"> 缺少 href")
                resolved = resolve_panel_ref(self.entry_rel, href, self.assets_dir)
                if PurePosixPath(resolved).suffix.lower() != ".css":
                    raise PanelBundleError(f"{self.entry_rel}: 样式表必须是 .css 文件: {resolved}")
                css_bytes = read_panel_file(self.plugin_root, self.assets_dir, resolved)
                try:
                    css_text = css_bytes.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise PanelBundleError(f"{resolved}: 样式表不是合法 UTF-8") from exc
                inlined = escape_style_content(_inline_css_urls(self.plugin_root, self.assets_dir, resolved, css_text))
                self.out.append(f"<style>\n{inlined}\n</style>")
                return

        if low == "script":
            for raw_name, _ in attrs:
                if raw_name.lower().startswith("on"):
                    raise PanelBundleError(f"{self.entry_rel}: 禁止在 <script> 上使用内联事件属性 {raw_name}=")
            safe_attrs = [(k, v) for k, v in attrs if k.lower() not in ("src", "integrity", "crossorigin", "nonce")]
            src = attr_map.get("src", "")
            if src:
                resolved = resolve_panel_ref(self.entry_rel, src, self.assets_dir)
                if PurePosixPath(resolved).suffix.lower() != ".js":
                    raise PanelBundleError(f"{self.entry_rel}: 脚本入口必须是 .js 文件: {resolved}")
                js_bytes = read_panel_file(self.plugin_root, self.assets_dir, resolved)
                try:
                    js_text = js_bytes.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise PanelBundleError(f"{resolved}: 脚本文件不是合法 UTF-8") from exc
                issues = _scan_js_text(resolved, js_text)
                if issues:
                    raise PanelBundleError(issues[0])
                escaped = escape_script_content(js_text)
                self.out.append(f"<script{_format_attrs(safe_attrs)}>\n{escaped}\n</script>")
                if not self_closing:
                    self._skip_external_script = True
                return
            if not self_closing:
                self._inline_tag = "script"
                self._inline_attrs = safe_attrs
                self._inline_buf = []
                return
            self.out.append(f"<script{_format_attrs(safe_attrs)}></script>")
            return

        if low == "style" and not self_closing:
            safe_attrs = self._validate_and_rewrite_attrs(low, attrs)
            self._inline_tag = "style"
            self._inline_attrs = safe_attrs
            self._inline_buf = []
            return

        rewritten = self._validate_and_rewrite_attrs(low, attrs)
        end = " />" if (self_closing and low not in _VOID_HTML_TAGS) else ">"
        self.out.append(f"<{tag}{_format_attrs(rewritten)}{end}")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_tag(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_tag(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if self._skip_external_script and low == "script":
            self._skip_external_script = False
            return
        if self._inline_tag == low:
            body = "".join(self._inline_buf)
            if low == "script":
                issues = _scan_js_text(self.entry_rel, body)
                if issues:
                    raise PanelBundleError(issues[0])
                safe_body = escape_script_content(body)
            else:
                safe_body = escape_style_content(_inline_css_urls(self.plugin_root, self.assets_dir, self.entry_rel, body))
            self.out.append(f"<{low}{_format_attrs(self._inline_attrs)}>{safe_body}</{low}>")
            self._inline_tag = None
            self._inline_attrs = []
            self._inline_buf = []
            return
        if low in _VOID_HTML_TAGS:
            return
        self.out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._skip_external_script:
            if data.strip():
                raise PanelBundleError(f"{self.entry_rel}: 带 src 的 <script> 标签内禁止同时写行内代码")
            return
        if self._inline_tag is not None:
            self._inline_buf.append(data)
            return
        self.out.append(data)

    def handle_entityref(self, name: str) -> None:
        chunk = f"&{name};"
        if self._inline_tag is not None:
            self._inline_buf.append(chunk)
        elif not self._skip_external_script:
            self.out.append(chunk)

    def handle_charref(self, name: str) -> None:
        chunk = f"&#{name};"
        if self._inline_tag is not None:
            self._inline_buf.append(chunk)
        elif not self._skip_external_script:
            self.out.append(chunk)

    def handle_comment(self, data: str) -> None:
        if self._inline_tag is None and not self._skip_external_script:
            self.out.append(f"<!--{data}-->")

    def handle_decl(self, decl: str) -> None:
        self.out.append(f"<!{decl}>")

    def finish(self) -> str:
        if self._inline_tag is not None or self._skip_external_script:
            raise PanelBundleError(f"{self.entry_rel}: 存在未闭合的 <script> 或 <style> 标签")
        return "".join(self.out)


def assemble_panel_bundle(plugin_root: Path, panel: pm.PanelEntrySpec) -> dict[str, str]:
    """Read, validate and inline a single panel's static files into ``{sha256, html}`` (<= 512 KiB)."""
    files = scan_panel_dir(plugin_root, panel.assets_dir)
    listed = {rel for rel, _ in files}
    if panel.entry not in listed:
        raise PanelBundleError(f"面板 {panel.id} 入口文件不存在: {panel.entry}")
    entry_bytes = read_panel_file(plugin_root, panel.assets_dir, panel.entry)
    try:
        entry_html = entry_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PanelBundleError(f"面板入口不是合法 UTF-8 文本: {panel.entry}") from exc

    assembler = _PanelHtmlAssembler(plugin_root, panel.assets_dir, panel.entry)
    assembler.feed(entry_html)
    assembler.close()
    assembled = assembler.finish()
    encoded = assembled.encode("utf-8")
    if len(encoded) > pm.PANEL_MAX_TOTAL_BYTES:
        raise PanelBundleError(
            f"面板 {panel.id} 装配后体积 {len(encoded)} B 超过单面板上限 {pm.PANEL_MAX_TOTAL_BYTES} B（512 KiB）"
        )
    return {
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "html": assembled,
    }


def assemble_plugin_panel(plugin_root: Path, manifest: pm.Manifest, panel_id: str) -> dict[str, str]:
    """Locate ``panel_id`` on ``manifest`` and return its assembled ``{sha256, html}`` bundle."""
    for panel in manifest.panels:
        if panel.id == panel_id:
            return assemble_panel_bundle(plugin_root, panel)
    raise PanelBundleError(f"插件 {manifest.id} 未声明面板: {panel_id!r}")


def validate_panel_assets(plugin_root: Path, manifest: pm.Manifest) -> list[str]:
    """Validate every declared panel's directory, files, total budget, forbidden APIs and assembled bundle."""
    if not manifest.panels:
        return []
    errors: list[str] = []
    seen_files: dict[str, int] = {}

    for panel in manifest.panels:
        try:
            files = scan_panel_dir(plugin_root, panel.assets_dir)
        except PanelBundleError as exc:
            errors.append(f"面板 {panel.id}: {exc}")
            continue

        listed = {rel for rel, _ in files}
        if panel.entry not in listed:
            errors.append(f"面板 {panel.id}: 入口文件不存在 {panel.entry}")
            continue

        for rel_posix, size in files:
            seen_files.setdefault(rel_posix, size)
            suffix = PurePosixPath(rel_posix).suffix.lower()
            try:
                raw = read_panel_file(plugin_root, panel.assets_dir, rel_posix)
            except PanelBundleError as exc:
                errors.append(f"面板 {panel.id}: {exc}")
                continue
            if suffix in _TEXT_EXTS:
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    errors.append(f"面板 {panel.id}: {rel_posix} 不是合法 UTF-8 文本")
                    continue
                for issue in scan_panel_text(rel_posix, text, suffix):
                    errors.append(f"面板 {panel.id}: {issue}")
            elif suffix in _BINARY_ASSET_MIMES:
                try:
                    _verify_binary_asset(rel_posix, raw)
                except PanelBundleError as exc:
                    errors.append(f"面板 {panel.id}: {exc}")

        try:
            assemble_panel_bundle(plugin_root, panel)
        except PanelBundleError as exc:
            errors.append(f"面板 {panel.id}: {exc}")

    total_plugin_bytes = sum(seen_files.values())
    if total_plugin_bytes > pm.PLUGIN_PANELS_MAX_TOTAL_BYTES:
        errors.append(
            f"插件全部面板静态资源总体积 {total_plugin_bytes} B 超过上限 {pm.PLUGIN_PANELS_MAX_TOTAL_BYTES} B（2 MiB）"
        )
    return errors
