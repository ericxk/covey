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
from urllib.parse import unquote, unquote_to_bytes

from covey.core import plugin_manifest as pm

_MAX_DIR_DEPTH = 16
_MAX_DATA_URI_DEPTH = 2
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

_FORBIDDEN_HTML_TAGS = frozenset({
    "iframe", "object", "embed", "base", "frame", "frameset", "applet", "foreignobject",
    "noscript", "xmp", "plaintext", "noembed", "noframes",
})
_FORBIDDEN_SVG_TAGS = _FORBIDDEN_HTML_TAGS | frozenset({"script", "textarea", "annotation-xml"})
_FORBIDDEN_INLINE_FOREIGN_TAGS = _FORBIDDEN_SVG_TAGS | frozenset({"style"})
_FOREIGN_ROOT_TAGS = frozenset({"svg", "math"})
_RCDATA_TAGS = frozenset({"textarea", "title"})
_FOREIGN_TEXT_TAGS = frozenset({"title", "desc"})
_SVG_ANIMATION_TAGS = frozenset({"animate", "set", "animatetransform", "animatemotion"})
_SVG_URL_PRESENTATION_ATTRS = frozenset({
    "fill", "stroke", "filter", "mask", "clip-path", "cursor",
    "marker", "marker-start", "marker-mid", "marker-end",
    "shape-inside", "shape-subtract", "offset-path",
})
_ALLOWED_SVG_NS_ATTRS = frozenset({
    "xmlns", "xmlns:xlink",
    "xml:space", "xml:lang", "xml:id",
    "xlink:href", "xlink:title", "xlink:type", "xlink:show", "xlink:actuate",
})
_SRCSET_DESC_RE = re.compile(r"^(?:\d+w|\d+(?:\.\d+)?x)$", re.I)
_URL_ATTRS = frozenset({
    "src",
    "href",
    "action",
    "formaction",
    "ping",
    "poster",
    "xlink:href",
    "srcset",
    "imagesrcset",
    "background",
    "cite",
    "data",
    "longdesc",
    "dynsrc",
    "lowsrc",
})
_DATA_URI_ALLOWED_ATTRS = frozenset({"src", "srcset", "imagesrcset", "poster", "background"})
_ALLOWED_SCRIPT_ATTRS = frozenset({"type", "defer", "async", "id", "class", "src"})
_ALLOWED_SCRIPT_TYPES = frozenset({"", "text/javascript", "application/javascript", "application/json"})
_VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_ALLOWED_SVG_XMLNS = frozenset({
    "http://www.w3.org/2000/svg",
    "https://www.w3.org/2000/svg",
    "http://www.w3.org/1999/xlink",
    "https://www.w3.org/1999/xlink",
    "http://www.w3.org/XML/1998/namespace",
    "http://www.w3.org/2000/xmlns/",
})
_SVG_XMLNS_DECL_RE = re.compile(
    r"""\bxmlns(?::[A-Za-z0-9_-]+)?\s*=\s*(?:"([^"]*)"|'([^']*)')""",
    re.I,
)
_MALFORMED_COMMENT_RE = re.compile(r"<!--\s*-?>|--!>")
_EXTERNAL_PROTO_RE = re.compile(r"(?:https?|wss?|ftp|file)://|(?:javascript|vbscript)\s*:", re.I)
_SCHEME_PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_QUOTED_PROTO_REL_RE = re.compile(r"""['"`]//[A-Za-z0-9][A-Za-z0-9.-]*""")
_CSS_HEX_ESCAPE_RE = re.compile(r"\\([0-9a-fA-F]{1,6})[ \t\n]?")
_CSS_CHAR_ESCAPE_RE = re.compile(r"\\([^\n0-9a-fA-F])")
_CSS_IMPORT_RE = re.compile(r"@import\b", re.I)
_CSS_EXPRESSION_RE = re.compile(r"\bexpression\s*\(", re.I)
_CSS_IMAGE_SET_RE = re.compile(r"(?:-webkit-)?image-set\s*\(", re.I)
_CSS_IMAGE_FUNC_RE = re.compile(r"(?<![A-Za-z0-9_-])image\s*\(", re.I)
_CSS_URL_TOKEN_RE = re.compile(r"\burl\s*\(", re.I)
_CSS_URL_RE = re.compile(
    r"""\burl\(\s*(?:"(?P<dq>(?:\\.|[^"\\])*)"|'(?P<sq>(?:\\.|[^'\\])*)'|(?P<uq>[^)'"\s]+))\s*\)""",
    re.I,
)
_SCRIPT_CLOSE_RE = re.compile(r"</(script)", re.I)
_STYLE_CLOSE_RE = re.compile(r"</(style)", re.I)
_XML_DECL_PI_RE = re.compile(r"^xml(?:\s|$)", re.I)
_DATA_SCHEME_INLINE_RE = re.compile(r"data\s*:", re.I)
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

_JS_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("eval()", re.compile(r"(?:(?:\b(?:window|self|globalThis|top|parent)\s*\??\.\s*)|(?<![A-Za-z0-9_$.]))eval\s*(?:\?\.\s*)?\(")),
    ("new Function()", re.compile(r"\bnew\s+Function\s*\(")),
    ("Function()", re.compile(r"(?:(?:\b(?:window|self|globalThis|top|parent)\s*\??\.\s*)|(?<![A-Za-z0-9_$.]))Function\s*(?:(?:\?\.\s*)?\(|`)")),
    ("window.open()", re.compile(r"(?:(?:\b(?:window|self|globalThis|top|parent)\s*\??\.\s*)|(?<![A-Za-z0-9_$.]))open\s*(?:\?\.\s*)?\(")),
    ("location", re.compile(r"\b(?:window|document|self|globalThis|top|parent)\s*\??\.\s*location\b|(?<![A-Za-z0-9_$.])location\b(?!\s*:)")),
    ("document.cookie", re.compile(r"\bdocument\s*\??\.\s*cookie\b")),
    ("window.top", re.compile(r"\b(?:window|self|globalThis)\s*\??\.\s*top\b|(?<![A-Za-z0-9_$.])top\s*\??\.\s*(?:location|postMessage|open|document|fetch|eval|Function)\b")),
    ("fetch()", re.compile(r"(?:(?:\b(?:window|self|globalThis|top|parent)\s*\??\.\s*)|(?<![A-Za-z0-9_$.]))fetch\s*(?:\?\.\s*)?\(")),
    (
        "bracketed dangerous API",
        re.compile(
            r"""\b(?:window|self|globalThis|top|parent|document|navigator)\s*(?:\?\.\s*)?\[\s*['"`]"""
            r"""(?:eval|Function|open|fetch|location|cookie|top|XMLHttpRequest|WebSocket|EventSource|sendBeacon|importScripts)"""
            r"""['"`]\s*\]"""
        ),
    ),
    ("XMLHttpRequest", re.compile(r"\bXMLHttpRequest\b")),
    ("WebSocket", re.compile(r"\bWebSocket\b")),
    ("EventSource", re.compile(r"\bEventSource\b")),
    ("navigator.sendBeacon", re.compile(r"\bnavigator\s*\??\.\s*sendBeacon\b")),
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


def _normalize_url_for_check(raw: str) -> str:
    unescaped = html.unescape(str(raw or ""))
    return re.sub(r"[\x00-\x20]+", "", unescaped).strip()


def _split_srcset_candidates(raw: str) -> list[tuple[str, str]]:
    """Split a ``srcset`` / ``imagesrcset`` attribute into ``[(url, descriptor), ...]`` per HTML5 rules."""
    text = str(raw or "").strip()
    out: list[tuple[str, str]] = []
    i, n = 0, len(text)
    while i < n:
        while i < n and (text[i].isspace() or text[i] == ","):
            i += 1
        if i >= n:
            break
        start = i
        if text[i : i + 5].lower() == "data:":
            while i < n and not text[i].isspace():
                i += 1
            raw_url = text[start:i]
            if raw_url.endswith(","):
                # Per HTML5 srcset parsing, a trailing comma terminates the candidate with no descriptor.
                url = raw_url.rstrip(",")
                if url:
                    out.append((url, ""))
                continue
            url = raw_url
        else:
            while i < n and not text[i].isspace() and text[i] != ",":
                i += 1
            url = text[start:i]
            if i < n and text[i] == ",":
                if url:
                    out.append((url, ""))
                i += 1
                continue
        desc_start = i
        while i < n and text[i] != ",":
            i += 1
        desc = text[desc_start:i].strip()
        if url:
            out.append((url, desc))
        if i < n and text[i] == ",":
            i += 1
    return out


def _check_data_uri(raw: str, allowed_mimes: frozenset[str], label: str, depth: int = 0) -> None:
    cleaned = html.unescape(str(raw or "")).strip()
    compact = re.sub(r"[\x00-\x20]+", "", cleaned)
    if not compact.lower().startswith("data:"):
        raise PanelBundleError(f"{label}不是合法 data URI")
    if not cleaned.lower().startswith("data:"):
        raise PanelBundleError(f"{label}的 data URI 协议头禁止包含空白或控制字符")
    raw_header, sep, raw_payload = cleaned[5:].partition(",")
    if not sep:
        raise PanelBundleError(f"{label}缺少 data URI 正文分隔符")
    if _CONTROL_CHAR_RE.search(raw_header):
        raise PanelBundleError(f"{label}的 data URI 头部包含非法控制字符")
    parts = [p.strip().lower() for p in raw_header.split(";")]
    mime = parts[0] if parts else ""
    if mime not in allowed_mimes:
        raise PanelBundleError(f"{label}的 data URI MIME 类型不在白名单内: {mime!r}")
    if "base64" in parts[1:-1]:
        raise PanelBundleError(f"{label}的 data URI 中 ;base64 必须作为最后一个参数")
    is_base64 = len(parts) > 1 and parts[-1] == "base64"
    extra_params = parts[1:-1] if is_base64 else parts[1:]
    for param in extra_params:
        if param and param not in ("charset=utf-8", "charset=us-ascii"):
            raise PanelBundleError(f"{label}的 data URI 包含不支持的头部参数: {param!r}")
    if is_base64:
        b64_text = re.sub(r"\s+", "", unquote(raw_payload))
        try:
            decoded = base64.b64decode(b64_text, validate=True)
        except (ValueError, UnicodeDecodeError) as exc:
            raise PanelBundleError(f"{label}的 data URI base64 载荷非法: {exc}") from exc
    else:
        decoded = unquote_to_bytes(raw_payload)
    if mime == "image/svg+xml":
        if depth >= _MAX_DATA_URI_DEPTH:
            raise PanelBundleError(f"{label}的 SVG data URI 嵌套层数超过上限 {_MAX_DATA_URI_DEPTH}")
        try:
            svg_text = decoded.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PanelBundleError(f"{label}的 SVG data URI 解码失败: {exc}") from exc
        issues = _scan_panel_text(f"{label}(data:image/svg+xml)", svg_text, ".svg", depth=depth + 1)
        if issues:
            raise PanelBundleError(issues[0])
        return
    slash_cleaned = cleaned.replace("\\", "/")
    slash_compact = compact.replace("\\", "/")
    if _EXTERNAL_PROTO_RE.search(slash_cleaned) or _EXTERNAL_PROTO_RE.search(slash_compact):
        raise PanelBundleError(f"{label}的 data URI 包含禁止的外链协议")


def _strip_css_comments(text: str) -> str:
    """Strip CSS ``/* ... */`` comments outside strings and unquoted ``url(...)`` per CSS Syntax Level 3."""
    # Per CSS Syntax Level 3 §3.3, U+0000 NULL in the input stream is replaced with U+FFFD (an ident code point).
    text = text.replace("\x00", "\ufffd")
    out: list[str] = []
    i, n = 0, len(text)
    quote: str | None = None
    hex_digits = "0123456789abcdefABCDEF"
    ws_chars = " \t\n\r\f"
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                out.append(ch)
                out.append(text[i + 1])
                i += 2
                continue
            out.append(ch)
            if ch == quote or ch in ("\n", "\r", "\f"):
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                break
            # Preserve token separation so stripping a comment never glues adjacent tokens (e.g. #/* */url()).
            out.append(" ")
            i = end + 2
            continue
        if ch == "<" and text[i : i + 4] == "<!--":
            # Per CSS Syntax Level 3 §4.3.1, <!-- is a standalone <CDO-token>, never a '--' ident prefix.
            out.append("<!--")
            i += 4
            continue
        is_valid_escape = ch == "\\" and i + 1 < n and text[i + 1] not in ("\n", "\r", "\f")
        if ch.isalnum() or ch in ("_", "-") or ord(ch) >= 0x80 or is_valid_escape:
            prev_raw = text[i - 1] if i > 0 else ""
            decoded: list[str] = []
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n and text[i + 1] not in ("\n", "\r", "\f"):
                    if text[i + 1] in hex_digits:
                        j = i + 1
                        limit = min(n, i + 7)
                        while j < limit and text[j] in hex_digits:
                            j += 1
                        code = int(text[i + 1 : j], 16)
                        if j < n:
                            if text[j : j + 2] == "\r\n":
                                j += 2
                            elif text[j] in ws_chars:
                                j += 1
                        out.append(text[i:j])
                        if len(decoded) < 5:
                            decoded.append(chr(code).lower() if 0 < code <= 0x10FFFF else "\ufffd")
                        i = j
                    else:
                        out.append(c)
                        out.append(text[i + 1])
                        if len(decoded) < 5:
                            decoded.append(text[i + 1].lower())
                        i += 2
                    continue
                if c.isalnum() or c in ("_", "-") or ord(c) >= 0x80:
                    out.append(c)
                    if len(decoded) < 5:
                        decoded.append(c.lower())
                    i += 1
                    continue
                break
            if prev_raw not in ("@", "#") and "".join(decoded) == "url" and i < n and text[i] == "(":
                out.append("(")
                i += 1
                while i < n and text[i] in ws_chars:
                    out.append(text[i])
                    i += 1
                if i < n and text[i] not in ('"', "'"):
                    # Per CSS Syntax Level 3 §4.3.6 / §4.3.14, unquoted url(...) consumes until unescaped ')'.
                    while i < n:
                        u = text[i]
                        if u == "\\" and i + 1 < n and text[i + 1] not in ("\n", "\r", "\f"):
                            out.append(u)
                            out.append(text[i + 1])
                            i += 2
                            continue
                        out.append(u)
                        i += 1
                        if u == ")":
                            break
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _normalize_css(text: str) -> str:
    # Normalize CRLF/CR/FF to LF first per CSS Syntax Level 3 so hex escapes and line continuations decode cleanly.
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
    no_comments = _strip_css_comments(normalized).replace("\\\n", "")

    def _hex_sub(match: re.Match[str]) -> str:
        code = int(match.group(1), 16)
        return chr(code) if 0 < code <= 0x10FFFF else ""

    unescaped = _CSS_HEX_ESCAPE_RE.sub(_hex_sub, no_comments)
    return _CSS_CHAR_ESCAPE_RE.sub(r"\1", unescaped)


def _extract_css_url_target(match: re.Match[str]) -> str:
    for group in ("dq", "sq", "uq"):
        val = match.group(group)
        if val is not None:
            return _normalize_css(val).strip()
    return ""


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


def _scan_css_text(rel_path: str, text: str, depth: int = 0) -> list[str]:
    issues: list[str] = []
    norm = _normalize_css(text)
    if _CSS_IMPORT_RE.search(text) or _CSS_IMPORT_RE.search(norm):
        issues.append(f"{rel_path}: 禁止 CSS @import，请改用 HTML <link rel=\"stylesheet\"> 引用包内样式")
    if _CSS_EXPRESSION_RE.search(text) or _CSS_EXPRESSION_RE.search(norm):
        issues.append(f"{rel_path}: 禁止 CSS expression()")
    if _EXTERNAL_PROTO_RE.search(text) or _EXTERNAL_PROTO_RE.search(norm):
        issues.append(f"{rel_path}: CSS 禁止包含外链 URL 或脚本协议")
    if _CSS_IMAGE_SET_RE.search(text) or _CSS_IMAGE_SET_RE.search(norm):
        issues.append(f"{rel_path}: 禁止 CSS image-set()，请改用普通 url() 引用包内静态资源")
    if _CSS_IMAGE_FUNC_RE.search(text) or _CSS_IMAGE_FUNC_RE.search(norm):
        issues.append(f"{rel_path}: 禁止 CSS image()，请改用普通 url() 引用包内静态资源")
    url_tokens = len(_CSS_URL_TOKEN_RE.findall(norm))
    url_matches = list(_CSS_URL_RE.finditer(norm))
    if url_tokens != len(url_matches):
        issues.append(f"{rel_path}: CSS url() 语法异常或包含未闭合引号")
    for match in url_matches:
        target = _extract_css_url_target(match)
        compact = _normalize_url_for_check(target)
        slash_compact = compact.replace("\\", "/")
        if slash_compact.startswith("//") or _EXTERNAL_PROTO_RE.search(slash_compact):
            issues.append(f"{rel_path}: CSS url() 禁止外链或协议相对路径: {target!r}")
        elif compact.lower().startswith("data:"):
            try:
                _check_data_uri(target, _ALLOWED_DATA_CSS_MIMES, f"{rel_path} CSS url()", depth=depth)
            except PanelBundleError as exc:
                issues.append(str(exc))
    return issues


def _check_script_attrs(rel_path: str, attrs: list[tuple[str, str | None]]) -> list[str]:
    issues: list[str] = []
    for raw_name, raw_val in attrs:
        name = raw_name.lower()
        val = "" if raw_val is None else raw_val.strip()
        if name.startswith("on"):
            issues.append(f"{rel_path}: 禁止在 <script> 上使用内联事件属性 {name}=")
            continue
        if name not in _ALLOWED_SCRIPT_ATTRS and not name.startswith("data-"):
            issues.append(f"{rel_path}: <script> 属性不在白名单内: {name}")
            continue
        if name == "type" and val:
            mime = val.split(";", 1)[0].strip().lower()
            if mime not in _ALLOWED_SCRIPT_TYPES:
                issues.append(f"{rel_path}: 禁止 <script type={val!r}>（仅允许经典脚本或 application/json）")
        if name == "src" and val:
            compact = _normalize_url_for_check(val)
            slash_compact = compact.replace("\\", "/")
            if _EXTERNAL_PROTO_RE.search(slash_compact) or slash_compact.startswith("//") or compact.lower().startswith("data:"):
                issues.append(f"{rel_path}: <script src> 禁止外链或 data URI: {val!r}")
    return issues


def _find_duplicate_attr(attrs: list[tuple[str, str | None]]) -> str | None:
    seen: set[str] = set()
    for raw_name, _ in attrs:
        low = raw_name.lower()
        if low in seen:
            return low
        seen.add(low)
    return None


def _check_fragment_only_css_urls(rel_path: str, label: str, raw_val: str) -> str | None:
    decoded = html.unescape(raw_val)
    norm = _normalize_css(decoded)
    if _CSS_IMAGE_SET_RE.search(norm) or _CSS_IMAGE_FUNC_RE.search(norm) or _CSS_EXPRESSION_RE.search(norm):
        return f"{rel_path}: {label} 禁止使用 CSS image()/image-set()/expression()"
    for candidate in (decoded, norm):
        slash = re.sub(r"[\x00-\x20]+", "", candidate).replace("\\", "/")
        if _EXTERNAL_PROTO_RE.search(slash):
            return f"{rel_path}: {label} 禁止外链或脚本协议"
    url_tokens = len(_CSS_URL_TOKEN_RE.findall(norm))
    if not url_tokens:
        return None
    url_matches = list(_CSS_URL_RE.finditer(norm))
    if url_tokens != len(url_matches):
        return f"{rel_path}: {label} 的 url() 语法异常或包含未闭合引号"
    for match in url_matches:
        target = _extract_css_url_target(match)
        compact = _normalize_url_for_check(target)
        if not compact.startswith("#"):
            return f"{rel_path}: {label} 的 url() 仅允许站内 #fragment 引用: {target!r}"
    return None


def _check_svg_animation_attr(rel_path: str, tag: str, name: str, val: str) -> str | None:
    local_tag = tag.rsplit(":", 1)[-1]
    if local_tag not in _SVG_ANIMATION_TAGS or not val:
        return None
    local_name = name.rsplit(":", 1)[-1]
    if local_name == "attributename":
        target = re.sub(r"\s+", "", html.unescape(val)).lower()
        target_local = target.rsplit(":", 1)[-1]
        if (
            target in _URL_ATTRS
            or target_local in _URL_ATTRS
            or target.startswith("on")
            or target_local.startswith("on")
            or target_local in ("style", "srcdoc")
        ):
            return f"{rel_path}: SVG <{tag} attributeName={val!r}> 禁止动画化敏感或链接属性"
        return None
    if local_name in ("to", "from", "values", "by"):
        segments = [val, *(part for part in val.split(";") if part.strip())]
        for seg in segments:
            url_err = _check_fragment_only_css_urls(rel_path, f"SVG <{tag} {name}>", seg)
            if url_err:
                return url_err
            compact = _normalize_url_for_check(seg)
            slash_compact = compact.replace("\\", "/")
            if (
                _EXTERNAL_PROTO_RE.search(slash_compact)
                or slash_compact.startswith("//")
                or compact.lower().startswith("data:")
                or _DATA_SCHEME_INLINE_RE.search(compact)
            ):
                return f"{rel_path}: SVG <{tag} {name}> 禁止外链、data URI 或脚本协议"
    return None


def _strip_allowed_svg_xmlns(svg_text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        uri = (match.group(1) if match.group(1) is not None else match.group(2) or "").strip()
        return "" if uri in _ALLOWED_SVG_XMLNS else match.group(0)

    return _SVG_XMLNS_DECL_RE.sub(_replace, svg_text)


class _MarkupScanner(HTMLParser):
    """Static tag/attribute/script/style scanner shared by HTML and SVG validation."""

    def __init__(self, rel_path: str, is_svg: bool, depth: int = 0, strict_assembled: bool = False) -> None:
        super().__init__(convert_charrefs=False)
        self.rel_path = rel_path
        self.is_svg = is_svg
        self._depth = depth
        self._strict_assembled = strict_assembled
        self._base_foreign_depth = 1 if is_svg else 0
        self._foreign_stack: list[str] = ["svg"] if is_svg else []
        self.issues: list[str] = []
        self.seen_tags: list[str] = []
        self._block_tag: str | None = None
        self._block_is_json = False
        self._block_in_svg = False
        self._block_buf: list[str] = []
        self._rcdata_tag: str | None = None
        self._data_tail = ""

    def _in_foreign(self) -> bool:
        return bool(self._foreign_stack)

    def _check_url_value(self, tag: str, name: str, val: str, rel_tokens: set[str]) -> None:
        compact = _normalize_url_for_check(val)
        if not compact:
            return
        local_name = name.rsplit(":", 1)[-1]
        if (name in ("href", "xlink:href") or local_name == "href") and compact.startswith("#"):
            return
        slash_compact = compact.replace("\\", "/")
        if _EXTERNAL_PROTO_RE.search(slash_compact) or slash_compact.startswith("//"):
            self.issues.append(f"{self.rel_path}: 属性 {name} 禁止外链或脚本协议: {val!r}")
            return
        if compact.lower().startswith("data:"):
            data_allowed = (name in _DATA_URI_ALLOWED_ATTRS) or (tag == "link" and name == "href" and "icon" in rel_tokens)
            if not data_allowed:
                self.issues.append(f"{self.rel_path}: <{tag} {name}> 禁止使用 data URI")
                return
            try:
                _check_data_uri(val, _ALLOWED_DATA_IMG_MIMES, f"{self.rel_path} 属性 {name}", depth=self._depth)
            except PanelBundleError as exc:
                self.issues.append(str(exc))
            return
        if self._strict_assembled:
            self.issues.append(f"{self.rel_path}: 成品 HTML 的 <{tag} {name}> 存在未内联的资源引用: {val!r}")

    def _check_tag(self, tag: str, attrs: list[tuple[str, str | None]], self_closing: bool = False) -> None:
        low = tag.lower()
        local_low = low.rsplit(":", 1)[-1]
        self.seen_tags.append(low)
        if self._rcdata_tag is not None:
            self.issues.append(f"{self.rel_path}: 禁止在 <{self._rcdata_tag}> 内嵌套标签 <{low}>")
            return
        dup = _find_duplicate_attr(attrs)
        if dup is not None:
            self.issues.append(f"{self.rel_path}: 禁止在 <{low}> 上重复声明属性 {dup}")
            return
        if self.is_svg and ":" in low:
            self.issues.append(f"{self.rel_path}: 独立 SVG 禁止使用带命名空间前缀的标签 <{low}>")
        if self._in_foreign():
            forbidden = _FORBIDDEN_SVG_TAGS if self.is_svg else _FORBIDDEN_INLINE_FOREIGN_TAGS
        else:
            forbidden = _FORBIDDEN_HTML_TAGS
        if low in forbidden or (self._in_foreign() and local_low in forbidden):
            self.issues.append(f"{self.rel_path}: 禁止使用 <{low}> 标签")
            return
        if self_closing and (low in ("script", "style", "textarea", "title", "desc") or (self._in_foreign() and local_low in ("script", "style", "textarea", "title", "desc"))):
            self.issues.append(f"{self.rel_path}: 禁止自闭合 <{low}/> 标签")
            return
        if low == "script":
            self.issues.extend(_check_script_attrs(self.rel_path, attrs))
            if self._strict_assembled and any(k.lower() == "src" and v for k, v in attrs):
                self.issues.append(f"{self.rel_path}: 成品 HTML 禁止残留外部 <script src>")
            return
        rel_tokens = {
            tok
            for k, v in attrs
            if k.lower() == "rel" and v
            for tok in v.lower().split()
        }
        if self._strict_assembled and low == "link" and "stylesheet" in rel_tokens:
            self.issues.append(f"{self.rel_path}: 成品 HTML 禁止残留未内联的样式表 <link>")
        for raw_name, raw_val in attrs:
            name = raw_name.lower()
            local_name = name.rsplit(":", 1)[-1]
            val = "" if raw_val is None else raw_val.strip()
            if self.is_svg and ":" in name and name not in _ALLOWED_SVG_NS_ATTRS:
                self.issues.append(f"{self.rel_path}: 独立 SVG 禁止使用自定义命名空间前缀属性 {name}")
            if name.startswith("on") or (self._in_foreign() and local_name.startswith("on")):
                self.issues.append(f"{self.rel_path}: 禁止内联事件属性 {name}=")
            if low == "meta" and name == "http-equiv":
                self.issues.append(f"{self.rel_path}: 禁止插件自写 <meta http-equiv>（CSP 由宿主统一注入）")
            if name == "ping":
                self.issues.append(f"{self.rel_path}: 禁止使用 ping 属性")
                continue
            if (name == "style" or (self._in_foreign() and local_name == "style")) and val:
                self.issues.extend(_scan_css_text(self.rel_path, html.unescape(val), depth=self._depth))
            if (name in _SVG_URL_PRESENTATION_ATTRS or (self._in_foreign() and local_name in _SVG_URL_PRESENTATION_ATTRS)) and val:
                pres_err = _check_fragment_only_css_urls(self.rel_path, f"<{low} {name}>", val)
                if pres_err:
                    self.issues.append(pres_err)
            anim_err = _check_svg_animation_attr(self.rel_path, low, name, val)
            if anim_err:
                self.issues.append(anim_err)
            if name in ("srcset", "imagesrcset") and val:
                for cand_url, desc in _split_srcset_candidates(val):
                    if desc and not _SRCSET_DESC_RE.fullmatch(desc):
                        self.issues.append(f"{self.rel_path}: <{low} {name}> 描述符非法: {desc!r}")
                    self._check_url_value(low, name, cand_url, rel_tokens)
            elif (name in _URL_ATTRS or (self._in_foreign() and local_name in _URL_ATTRS)) and val:
                self._check_url_value(low, name, val, rel_tokens)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._data_tail = ""
        low = tag.lower()
        local_low = low.rsplit(":", 1)[-1]
        was_rcdata = self._rcdata_tag is not None
        self._check_tag(tag, attrs, self_closing=False)
        if was_rcdata:
            return
        if low in _FOREIGN_ROOT_TAGS:
            self._foreign_stack.append(low)
        if (low in _RCDATA_TAGS and not self._in_foreign()) or (self._in_foreign() and local_low in _FOREIGN_TEXT_TAGS):
            self._rcdata_tag = low
            return
        if (local_low == "style" and (not self._in_foreign() or self.is_svg)) or (low == "script" and not self._in_foreign()):
            has_src = any(k.lower() == "src" and v for k, v in attrs)
            if local_low == "style" or not has_src:
                script_type = ""
                if low == "script":
                    for k, v in attrs:
                        if k.lower() == "type" and v:
                            script_type = v.split(";", 1)[0].strip().lower()
                            break
                self._block_tag = low
                self._block_is_json = (low == "script" and script_type == "application/json")
                self._block_in_svg = self._in_foreign()
                self._block_buf = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._data_tail = ""
        self._check_tag(tag, attrs, self_closing=True)

    def handle_data(self, data: str) -> None:
        if self._rcdata_tag is not None:
            self._data_tail = ""
            if "<" in data or ">" in data:
                self.issues.append(f"{self.rel_path}: 禁止在 <{self._rcdata_tag}> 内包含原始尖括号")
            return
        if self._block_tag is not None:
            self._data_tail = ""
            if self._block_tag.rsplit(":", 1)[-1] == "style" and self._block_in_svg and ("<" in data or ">" in data or "&" in data):
                self.issues.append(f"{self.rel_path}: 禁止在 SVG <style> 内包含实体或尖括号")
            self._block_buf.append(data)
            return
        combined = self._data_tail + data
        if "<!--" in combined:
            self.issues.append(f"{self.rel_path}: 禁止未闭合的 HTML 注释")
        self._data_tail = combined[-3:]

    def handle_entityref(self, name: str) -> None:
        self._data_tail = ""
        if self._block_tag is not None and self._block_tag.rsplit(":", 1)[-1] == "style" and self._block_in_svg:
            self.issues.append(f"{self.rel_path}: 禁止在 SVG <style> 内使用字符实体 &{name};")
        if self._block_tag is not None:
            self._block_buf.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._data_tail = ""
        if self._block_tag is not None and self._block_tag.rsplit(":", 1)[-1] == "style" and self._block_in_svg:
            self.issues.append(f"{self.rel_path}: 禁止在 SVG <style> 内使用字符实体 &#{name};")
        if self._block_tag is not None:
            self._block_buf.append(f"&#{name};")

    def handle_endtag(self, tag: str) -> None:
        self._data_tail = ""
        low = tag.lower()
        if self._rcdata_tag is not None:
            if low == self._rcdata_tag:
                self._rcdata_tag = None
            else:
                self.issues.append(f"{self.rel_path}: <{self._rcdata_tag}> 内禁止出现非匹配结束标签 </{low}>")
            return
        if self._block_tag == low:
            body = "".join(self._block_buf)
            if low == "script":
                if self._block_is_json:
                    if _EXTERNAL_PROTO_RE.search(body):
                        self.issues.append(f"{self.rel_path}: JSON 脚本块禁止包含外链 URL 或脚本协议")
                else:
                    self.issues.extend(_scan_js_text(self.rel_path, body))
            elif low.rsplit(":", 1)[-1] == "style":
                self.issues.extend(_scan_css_text(self.rel_path, body, depth=self._depth))
                if self._block_in_svg:
                    unescaped_once = html.unescape(body)
                    unescaped_twice = html.unescape(unescaped_once)
                    if unescaped_once != body or unescaped_twice != unescaped_once:
                        self.issues.append(f"{self.rel_path}: 禁止在 SVG <style> 内包含实体编码")
                    self.issues.extend(_scan_css_text(self.rel_path, unescaped_twice, depth=self._depth))
            self._block_tag = None
            self._block_is_json = False
            self._block_in_svg = False
            self._block_buf = []
        if low in _FOREIGN_ROOT_TAGS and len(self._foreign_stack) > self._base_foreign_depth and self._foreign_stack[-1] == low:
            self._foreign_stack.pop()

    def handle_comment(self, data: str) -> None:
        self._data_tail = ""
        if self._strict_assembled:
            self.issues.append(f"{self.rel_path}: 成品 HTML 不应包含 HTML 注释")
            return
        if self._rcdata_tag is not None:
            self.issues.append(f"{self.rel_path}: 禁止在 <{self._rcdata_tag}> 内包含 HTML 注释")
            return
        if data.startswith((">", "->")) or "--!>" in data or "<!--" in data or "-->" in data:
            self.issues.append(f"{self.rel_path}: 禁止畸形或可提前闭合的 HTML 注释")

    def parse_marked_section(self, i: int, report: int = 1) -> int:
        self._data_tail = ""
        self.issues.append(f"{self.rel_path}: 禁止 marked section 或 CDATA 声明")
        end = self.rawdata.find(">", i + 3)
        return len(self.rawdata) if end == -1 else end + 1

    def handle_decl(self, decl: str) -> None:
        self._data_tail = ""
        if self._rcdata_tag is not None:
            self.issues.append(f"{self.rel_path}: 禁止在 <{self._rcdata_tag}> 内包含声明")
            return
        if decl.strip().lower() != "doctype html":
            self.issues.append(f"{self.rel_path}: 禁止非标准声明 <!{decl}>")

    def unknown_decl(self, data: str) -> None:
        self._data_tail = ""
        self.issues.append(f"{self.rel_path}: 禁止未知声明或 CDATA 块")

    def handle_pi(self, data: str) -> None:
        self._data_tail = ""
        stripped = data.lstrip()
        if (
            self._rcdata_tag is not None
            or not self.is_svg
            or not _XML_DECL_PI_RE.match(stripped)
            or _EXTERNAL_PROTO_RE.search(stripped)
            or "//" in stripped
        ):
            self.issues.append(f"{self.rel_path}: 禁止处理指令 <?...?>")


def _scan_panel_text(rel_path: str, text: str, suffix: str, depth: int = 0) -> list[str]:
    ext = suffix.lower()
    if ext == ".js":
        return _scan_js_text(rel_path, text)
    if ext == ".css":
        return _scan_css_text(rel_path, text, depth=depth)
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
        issues = []
        if _MALFORMED_COMMENT_RE.search(text):
            issues.append(f"{rel_path}: 禁止畸形或可提前闭合的 HTML 注释（<!--> / <!---> / --!>）")
        scanner = _MarkupScanner(rel_path, is_svg=(ext == ".svg"), depth=depth)
        try:
            scanner.feed(text)
            scanner.close()
        except AssertionError as exc:
            issues.append(f"{rel_path}: 存在畸形 HTML/SVG 声明或语法（{exc}）")
        if scanner._block_tag is not None:
            scanner.issues.append(f"{rel_path}: 存在未闭合的 <{scanner._block_tag}> 标签")
        if scanner._rcdata_tag is not None:
            scanner.issues.append(f"{rel_path}: 存在未闭合的 <{scanner._rcdata_tag}> 标签")
        issues.extend(scanner.issues)
        if ext == ".svg":
            scrubbed = _strip_allowed_svg_xmlns(text).replace("\\", "/")
            scrubbed_unescaped = _strip_allowed_svg_xmlns(html.unescape(text)).replace("\\", "/")
            if _EXTERNAL_PROTO_RE.search(scrubbed) or _EXTERNAL_PROTO_RE.search(scrubbed_unescaped):
                issues.append(f"{rel_path}: SVG 禁止包含外链 URL 或脚本协议")
        return issues
    return []


def scan_panel_text(rel_path: str, text: str, suffix: str) -> list[str]:
    """Scan a panel text asset (``.html``/``.js``/``.css``/``.svg``/``.json``) for forbidden URLs or APIs."""
    return _scan_panel_text(rel_path, text, suffix, depth=0)


def _inline_css_urls(
    plugin_root: Path,
    assets_dir: str,
    css_rel_path: str,
    css_text: str,
    *,
    max_bytes: int = pm.PANEL_MAX_TOTAL_BYTES,
    file_cache: dict[str, bytes] | None = None,
    data_uri_cache: dict[str, str] | None = None,
) -> str:
    issues = _scan_css_text(css_rel_path, css_text)
    if issues:
        raise PanelBundleError(issues[0])

    parts: list[str] = []
    used_bytes = 0
    cursor = 0

    def _push(chunk: str) -> None:
        nonlocal used_bytes
        if not chunk:
            return
        used_bytes += len(chunk.encode("utf-8"))
        if used_bytes > max_bytes:
            raise PanelBundleError(
                f"面板静态资源在 CSS 内联阶段已超过单面板上限 {pm.PANEL_MAX_TOTAL_BYTES} B（512 KiB）"
            )
        parts.append(chunk)

    for match in _CSS_URL_RE.finditer(css_text):
        _push(css_text[cursor : match.start()])
        cursor = match.end()
        target = _extract_css_url_target(match)
        compact = _normalize_url_for_check(target)
        if compact.lower().startswith("data:"):
            _check_data_uri(target, _ALLOWED_DATA_CSS_MIMES, f"{css_rel_path} CSS url()")
            _push(f'url("{target}")')
            continue
        resolved = resolve_panel_ref(css_rel_path, target, assets_dir)
        uri = data_uri_cache.get(resolved) if data_uri_cache is not None else None
        if uri is None:
            raw = file_cache.get(resolved) if file_cache is not None else None
            if raw is None:
                raw = read_panel_file(plugin_root, assets_dir, resolved)
                if file_cache is not None:
                    file_cache[resolved] = raw
            mime = _verify_binary_asset(resolved, raw)
            b64 = base64.b64encode(raw).decode("ascii")
            uri = f"data:{mime};base64,{b64}"
            if data_uri_cache is not None:
                data_uri_cache[resolved] = uri
        _push(f'url("{uri}")')
    _push(css_text[cursor:])
    return "".join(parts)


def _format_attrs(attrs: list[tuple[str, str | None]]) -> str:
    parts: list[str] = []
    for name, val in attrs:
        if val is None:
            parts.append(f" {name}")
        else:
            parts.append(f' {name}="{html.escape(val, quote=True)}"')
    return "".join(parts)


class _PanelHtmlAssembler(HTMLParser):
    """Rewrite a panel entry HTML into a self-contained zero-external-origin HTML document with incremental size guard."""

    def __init__(self, plugin_root: Path, assets_dir: str, entry_rel: str) -> None:
        super().__init__(convert_charrefs=False)
        self.plugin_root = plugin_root
        self.assets_dir = assets_dir
        self.entry_rel = entry_rel
        self.out: list[str] = []
        self.emitted_tags: list[str] = []
        self._max_bytes = pm.PANEL_MAX_TOTAL_BYTES
        self._total_bytes = 0
        self._inline_bytes = 0
        self._file_cache: dict[str, bytes] = {}
        self._data_uri_cache: dict[str, str] = {}
        self._foreign_stack: list[str] = []
        self._rcdata_tag: str | None = None
        self._inline_tag: str | None = None
        self._inline_is_json = False
        self._inline_attrs: list[tuple[str, str | None]] = []
        self._inline_buf: list[str] = []
        self._skip_external_script = False
        self._data_tail = ""

    def _remaining_bytes(self) -> int:
        return max(0, self._max_bytes - self._total_bytes)

    def _append_out(self, chunk: str) -> None:
        if not chunk:
            return
        self._total_bytes += len(chunk.encode("utf-8"))
        if self._total_bytes > self._max_bytes:
            raise PanelBundleError(
                f"面板装配体积超过单面板上限 {self._max_bytes} B（512 KiB），已提前中止"
            )
        self.out.append(chunk)

    def _append_inline(self, chunk: str) -> None:
        if not chunk:
            return
        self._inline_bytes += len(chunk.encode("utf-8"))
        if self._total_bytes + self._inline_bytes > self._max_bytes:
            raise PanelBundleError(
                f"面板内联块体积超过单面板上限 {self._max_bytes} B（512 KiB），已提前中止"
            )
        self._inline_buf.append(chunk)

    def _read_cached(self, rel_path: str) -> bytes:
        cached = self._file_cache.get(rel_path)
        if cached is not None:
            return cached
        data = read_panel_file(self.plugin_root, self.assets_dir, rel_path)
        self._file_cache[rel_path] = data
        return data

    def _asset_to_data_uri(self, resolved: str) -> str:
        cached = self._data_uri_cache.get(resolved)
        if cached is not None:
            return cached
        raw = self._read_cached(resolved)
        mime = _verify_binary_asset(resolved, raw)
        uri = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        self._data_uri_cache[resolved] = uri
        return uri

    def _rewrite_srcset(self, tag: str, attr_name: str, raw_val: str, budget: int | None = None) -> str:
        rewritten_items: list[str] = []
        used = 0
        limit = self._remaining_bytes() if budget is None else max(0, budget)
        for cand_url, desc in _split_srcset_candidates(raw_val):
            if desc and not _SRCSET_DESC_RE.fullmatch(desc):
                raise PanelBundleError(f"{self.entry_rel}: <{tag} {attr_name}> 描述符非法: {desc!r}")
            compact = _normalize_url_for_check(cand_url)
            slash_compact = compact.replace("\\", "/")
            if _EXTERNAL_PROTO_RE.search(slash_compact) or slash_compact.startswith("//") or slash_compact.startswith("/"):
                raise PanelBundleError(f"{self.entry_rel}: <{tag} {attr_name}> 禁止外链或绝对路径: {cand_url!r}")
            if compact.lower().startswith("data:"):
                _check_data_uri(cand_url, _ALLOWED_DATA_IMG_MIMES, f"{self.entry_rel} <{tag} {attr_name}>")
                entry = f"{cand_url} {desc}".strip()
            else:
                resolved = resolve_panel_ref(self.entry_rel, cand_url, self.assets_dir)
                uri = self._asset_to_data_uri(resolved)
                entry = f"{uri} {desc}".strip()
            used += len(entry.encode("utf-8")) + 2
            if used > limit:
                raise PanelBundleError(
                    f"面板 {attr_name} 内联体积超过单面板上限 {self._max_bytes} B（512 KiB）"
                )
            rewritten_items.append(entry)
        return ", ".join(rewritten_items)

    def _validate_and_rewrite_attrs(self, tag: str, attrs: list[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
        rewritten: list[tuple[str, str | None]] = []
        tag_budget = self._remaining_bytes()
        tag_used = len(tag.encode("utf-8")) + 4

        def _append_attr(attr_name: str, attr_val: str | None) -> None:
            nonlocal tag_used
            if attr_val is None:
                delta = len(attr_name.encode("utf-8")) + 1
            else:
                delta = len(attr_name.encode("utf-8")) + len(html.escape(attr_val, quote=True).encode("utf-8")) + 4
            tag_used += delta
            if tag_used > tag_budget:
                raise PanelBundleError(
                    f"面板 <{tag}> 属性内联体积超过单面板上限 {self._max_bytes} B（512 KiB），已提前中止"
                )
            rewritten.append((attr_name, attr_val))

        rel_tokens = {
            tok
            for k, v in attrs
            if k.lower() == "rel" and v
            for tok in v.lower().split()
        }
        for raw_name, raw_val in attrs:
            name = raw_name.lower()
            local_name = name.rsplit(":", 1)[-1]
            val = "" if raw_val is None else raw_val.strip()
            if name.startswith("on") or (self._foreign_stack and local_name.startswith("on")):
                raise PanelBundleError(f"{self.entry_rel}: 禁止内联事件属性 {name}=")
            if tag == "meta" and name == "http-equiv":
                raise PanelBundleError(f"{self.entry_rel}: 禁止自写 <meta http-equiv>（CSP 由宿主锁死）")
            if name == "ping":
                raise PanelBundleError(f"{self.entry_rel}: 禁止使用 ping 属性")
            if (name in _SVG_URL_PRESENTATION_ATTRS or (self._foreign_stack and local_name in _SVG_URL_PRESENTATION_ATTRS)) and val:
                pres_err = _check_fragment_only_css_urls(self.entry_rel, f"<{tag} {name}>", val)
                if pres_err:
                    raise PanelBundleError(pres_err)
            anim_err = _check_svg_animation_attr(self.entry_rel, tag, name, val)
            if anim_err:
                raise PanelBundleError(anim_err)
            if name == "style" and val:
                inlined_style = _inline_css_urls(
                    self.plugin_root,
                    self.assets_dir,
                    self.entry_rel,
                    html.unescape(val),
                    max_bytes=max(0, tag_budget - tag_used),
                    file_cache=self._file_cache,
                    data_uri_cache=self._data_uri_cache,
                )
                _append_attr(raw_name, inlined_style)
                continue
            if name in ("srcset", "imagesrcset") and val:
                _append_attr(raw_name, self._rewrite_srcset(tag, name, val, budget=max(0, tag_budget - tag_used)))
                continue
            if (name in _URL_ATTRS or (self._foreign_stack and local_name in _URL_ATTRS)) and val:
                compact = _normalize_url_for_check(val)
                if (name in ("href", "xlink:href") or (self._foreign_stack and local_name == "href")) and compact.startswith("#"):
                    _append_attr(raw_name, val)
                    continue
                if compact.lower().startswith("data:"):
                    data_allowed = (name in _DATA_URI_ALLOWED_ATTRS) or (
                        tag == "link" and name == "href" and "icon" in rel_tokens
                    )
                    if not data_allowed:
                        raise PanelBundleError(f"{self.entry_rel}: <{tag} {name}> 禁止使用 data URI")
                    _check_data_uri(val, _ALLOWED_DATA_IMG_MIMES, f"{self.entry_rel} <{tag} {name}>")
                    _append_attr(raw_name, val)
                    continue
                slash_compact = compact.replace("\\", "/")
                if _EXTERNAL_PROTO_RE.search(slash_compact) or slash_compact.startswith("//") or slash_compact.startswith("/"):
                    raise PanelBundleError(f"{self.entry_rel}: <{tag} {name}> 禁止外链或绝对路径: {val!r}")
                if (tag in ("img", "source") and name == "src") or (tag == "link" and name == "href"):
                    resolved = resolve_panel_ref(self.entry_rel, val, self.assets_dir)
                    _append_attr(raw_name, self._asset_to_data_uri(resolved))
                    continue
                raise PanelBundleError(f"{self.entry_rel}: <{tag} {name}> 不支持的外部资源引用: {val!r}")
            _append_attr(raw_name, raw_val)
        return rewritten

    def _handle_tag(self, tag: str, attrs: list[tuple[str, str | None]], self_closing: bool) -> None:
        low = tag.lower()
        if self._rcdata_tag is not None:
            raise PanelBundleError(f"{self.entry_rel}: 禁止在 <{self._rcdata_tag}> 内嵌套标签 <{low}>")
        dup = _find_duplicate_attr(attrs)
        if dup is not None:
            raise PanelBundleError(f"{self.entry_rel}: 禁止在 <{low}> 上重复声明属性 {dup}")
        forbidden = _FORBIDDEN_INLINE_FOREIGN_TAGS if self._foreign_stack else _FORBIDDEN_HTML_TAGS
        if low in forbidden:
            raise PanelBundleError(f"{self.entry_rel}: 禁止使用 <{low}> 标签")
        if self_closing and low in ("script", "style", "textarea", "title", "desc"):
            raise PanelBundleError(f"{self.entry_rel}: 禁止自闭合 <{low}/> 标签")
        attr_map: dict[str, str] = {}
        for k, v in attrs:
            attr_map.setdefault(k.lower(), "" if v is None else v.strip())

        if low == "link":
            rel_tokens = set(attr_map.get("rel", "").lower().split())
            if "stylesheet" in rel_tokens:
                href = attr_map.get("href", "")
                if not href:
                    raise PanelBundleError(f"{self.entry_rel}: <link rel=\"stylesheet\"> 缺少 href")
                resolved = resolve_panel_ref(self.entry_rel, href, self.assets_dir)
                if PurePosixPath(resolved).suffix.lower() != ".css":
                    raise PanelBundleError(f"{self.entry_rel}: 样式表必须是 .css 文件: {resolved}")
                css_bytes = self._read_cached(resolved)
                try:
                    css_text = css_bytes.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise PanelBundleError(f"{resolved}: 样式表不是合法 UTF-8") from exc
                inlined = escape_style_content(
                    _inline_css_urls(
                        self.plugin_root,
                        self.assets_dir,
                        resolved,
                        css_text,
                        max_bytes=self._remaining_bytes(),
                        file_cache=self._file_cache,
                        data_uri_cache=self._data_uri_cache,
                    )
                )
                self.emitted_tags.append("style")
                self._append_out(f"<style>\n{inlined}\n</style>")
                return

        if low == "script":
            script_issues = _check_script_attrs(self.entry_rel, attrs)
            if script_issues:
                raise PanelBundleError(script_issues[0])
            safe_attrs = [(k, v) for k, v in attrs if k.lower() != "src"]
            src = attr_map.get("src", "")
            script_type = attr_map.get("type", "").split(";", 1)[0].strip().lower()
            if src:
                resolved = resolve_panel_ref(self.entry_rel, src, self.assets_dir)
                if PurePosixPath(resolved).suffix.lower() != ".js":
                    raise PanelBundleError(f"{self.entry_rel}: 脚本入口必须是 .js 文件: {resolved}")
                js_bytes = self._read_cached(resolved)
                try:
                    js_text = js_bytes.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise PanelBundleError(f"{resolved}: 脚本文件不是合法 UTF-8") from exc
                issues = _scan_js_text(resolved, js_text)
                if issues:
                    raise PanelBundleError(issues[0])
                escaped = escape_script_content(js_text)
                self.emitted_tags.append("script")
                self._append_out(f"<script{_format_attrs(safe_attrs)}>\n{escaped}\n</script>")
                self._skip_external_script = True
                return
            self._inline_tag = "script"
            self._inline_is_json = (script_type == "application/json")
            self._inline_attrs = safe_attrs
            self._inline_buf = []
            self._inline_bytes = 0
            return

        if low == "style":
            safe_attrs = self._validate_and_rewrite_attrs(low, attrs)
            self._inline_tag = "style"
            self._inline_is_json = False
            self._inline_attrs = safe_attrs
            self._inline_buf = []
            self._inline_bytes = 0
            return

        rewritten = self._validate_and_rewrite_attrs(low, attrs)
        end = " />" if (self_closing and low not in _VOID_HTML_TAGS) else ">"
        self.emitted_tags.append(low)
        self._append_out(f"<{tag}{_format_attrs(rewritten)}{end}")
        if low in _FOREIGN_ROOT_TAGS and not self_closing:
            self._foreign_stack.append(low)
        if not self_closing and (low in _RCDATA_TAGS or (self._foreign_stack and low in _FOREIGN_TEXT_TAGS)):
            self._rcdata_tag = low

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._data_tail = ""
        self._handle_tag(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._data_tail = ""
        self._handle_tag(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        self._data_tail = ""
        low = tag.lower()
        if self._rcdata_tag is not None:
            if low != self._rcdata_tag:
                raise PanelBundleError(f"{self.entry_rel}: <{self._rcdata_tag}> 内禁止出现非匹配结束标签 </{low}>")
            self._rcdata_tag = None
            self._append_out(f"</{tag}>")
            return
        if self._skip_external_script and low == "script":
            self._skip_external_script = False
            return
        if self._inline_tag == low:
            body = "".join(self._inline_buf)
            if low == "script":
                if self._inline_is_json:
                    if _EXTERNAL_PROTO_RE.search(body):
                        raise PanelBundleError(f"{self.entry_rel}: JSON 脚本块禁止包含外链 URL 或脚本协议")
                else:
                    issues = _scan_js_text(self.entry_rel, body)
                    if issues:
                        raise PanelBundleError(issues[0])
                safe_body = escape_script_content(body)
            else:
                safe_body = escape_style_content(
                    _inline_css_urls(
                        self.plugin_root,
                        self.assets_dir,
                        self.entry_rel,
                        body,
                        max_bytes=self._remaining_bytes(),
                        file_cache=self._file_cache,
                        data_uri_cache=self._data_uri_cache,
                    )
                )
            self.emitted_tags.append(low)
            self._append_out(f"<{low}{_format_attrs(self._inline_attrs)}>{safe_body}</{low}>")
            self._inline_tag = None
            self._inline_is_json = False
            self._inline_attrs = []
            self._inline_buf = []
            self._inline_bytes = 0
            return
        if low in _VOID_HTML_TAGS:
            return
        if low in _FOREIGN_ROOT_TAGS and self._foreign_stack and self._foreign_stack[-1] == low:
            self._foreign_stack.pop()
        self._append_out(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._rcdata_tag is not None:
            self._data_tail = ""
            if "<" in data or ">" in data:
                raise PanelBundleError(f"{self.entry_rel}: 禁止在 <{self._rcdata_tag}> 内包含原始尖括号")
            self._append_out(data)
            return
        if self._skip_external_script:
            self._data_tail = ""
            if data.strip():
                raise PanelBundleError(f"{self.entry_rel}: 带 src 的 <script> 标签内禁止同时写行内代码")
            return
        if self._inline_tag is not None:
            self._data_tail = ""
            self._append_inline(data)
            return
        combined = self._data_tail + data
        if "<!--" in combined:
            raise PanelBundleError(f"{self.entry_rel}: 禁止未闭合的 HTML 注释")
        self._data_tail = combined[-3:]
        self._append_out(data.replace("<", "&lt;").replace(">", "&gt;"))

    def handle_entityref(self, name: str) -> None:
        self._data_tail = ""
        chunk = f"&{name};"
        if self._inline_tag is not None:
            self._append_inline(chunk)
        elif not self._skip_external_script:
            self._append_out(chunk)

    def handle_charref(self, name: str) -> None:
        self._data_tail = ""
        chunk = f"&#{name};"
        if self._inline_tag is not None:
            self._append_inline(chunk)
        elif not self._skip_external_script:
            self._append_out(chunk)

    def handle_comment(self, data: str) -> None:
        self._data_tail = ""
        if self._rcdata_tag is not None:
            raise PanelBundleError(f"{self.entry_rel}: 禁止在 <{self._rcdata_tag}> 内包含 HTML 注释")
        # Always drop HTML comments from the assembled bundle to eliminate HTML5 comment parsing differentials.
        return

    def parse_marked_section(self, i: int, report: int = 1) -> int:
        self._data_tail = ""
        raise PanelBundleError(f"{self.entry_rel}: 禁止 marked section 或 CDATA 声明")

    def handle_decl(self, decl: str) -> None:
        self._data_tail = ""
        if self._rcdata_tag is not None:
            raise PanelBundleError(f"{self.entry_rel}: 禁止在 <{self._rcdata_tag}> 内包含声明")
        if decl.strip().lower() != "doctype html":
            raise PanelBundleError(f"{self.entry_rel}: 禁止非标准声明 <!{decl}>")
        self._append_out(f"<!{decl}>")

    def unknown_decl(self, data: str) -> None:
        self._data_tail = ""
        raise PanelBundleError(f"{self.entry_rel}: 禁止未知声明或 CDATA 块")

    def handle_pi(self, data: str) -> None:
        self._data_tail = ""
        raise PanelBundleError(f"{self.entry_rel}: 禁止处理指令 <?...?>")

    def finish(self) -> str:
        if self._inline_tag is not None or self._skip_external_script:
            raise PanelBundleError(f"{self.entry_rel}: 存在未闭合的 <script> 或 <style> 标签")
        if self._rcdata_tag is not None:
            raise PanelBundleError(f"{self.entry_rel}: 存在未闭合的 <{self._rcdata_tag}> 标签")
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

    entry_issues = scan_panel_text(panel.entry, entry_html, ".html")
    if entry_issues:
        raise PanelBundleError(entry_issues[0])

    assembler = _PanelHtmlAssembler(plugin_root, panel.assets_dir, panel.entry)
    try:
        assembler.feed(entry_html)
        assembler.close()
    except AssertionError as exc:
        raise PanelBundleError(f"{panel.entry}: 存在畸形 HTML/SVG 声明或语法（{exc}）") from exc
    assembled = assembler.finish()
    # Second-pass structured verification on the assembled HTML to guarantee zero synthesized tags, attrs or external URLs.
    if _MALFORMED_COMMENT_RE.search(assembled):
        raise PanelBundleError(f"{panel.entry}: 成品 HTML 二次校验发现畸形注释")
    verifier = _MarkupScanner(panel.entry, is_svg=False, depth=0, strict_assembled=True)
    try:
        verifier.feed(assembled)
        verifier.close()
    except AssertionError as exc:
        raise PanelBundleError(f"{panel.entry}: 成品 HTML 二次校验解析异常（{exc}）") from exc
    if verifier._block_tag is not None:
        raise PanelBundleError(f"{panel.entry}: 成品 HTML 存在未闭合的 <{verifier._block_tag}> 标签")
    if verifier._rcdata_tag is not None:
        raise PanelBundleError(f"{panel.entry}: 成品 HTML 存在未闭合的 <{verifier._rcdata_tag}> 标签")
    if verifier.issues:
        raise PanelBundleError(f"成品 HTML 二次校验未通过: {verifier.issues[0]}")
    if verifier.seen_tags != assembler.emitted_tags:
        raise PanelBundleError(f"{panel.entry}: 成品 HTML 二次校验发现非预期合成标签")
    encoded = assembled.encode("utf-8")
    if len(encoded) > pm.PANEL_MAX_TOTAL_BYTES:
        raise PanelBundleError(
            f"面板 {panel.id} 装配后体积 {len(encoded)} B 超过单面板上限 {pm.PANEL_MAX_TOTAL_BYTES} B（512 KiB）"
        )
    return {
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "html": assembled,
    }


def check_plugin_panels_total_bytes(
    plugin_root: Path,
    manifest: pm.Manifest,
    required_panel_id: str = "",
) -> int:
    """Ensure combined static assets across all declared panels of ``manifest`` stay within 2 MiB."""
    seen_files: dict[str, int] = {}
    for panel in manifest.panels:
        try:
            files = scan_panel_dir(plugin_root, panel.assets_dir)
        except PanelBundleError:
            if panel.id == required_panel_id:
                raise
            # Ignore absent sibling panel dirs during targeted single-panel assembly while still rejecting real violations.
            target_dir = plugin_root / PurePosixPath(panel.assets_dir)
            if target_dir.exists() or target_dir.is_symlink():
                raise
            continue
        for rel_posix, size in files:
            seen_files.setdefault(rel_posix, size)
    total = sum(seen_files.values())
    if total > pm.PLUGIN_PANELS_MAX_TOTAL_BYTES:
        raise PanelBundleError(
            f"插件全部面板静态资源总体积 {total} B 超过上限 {pm.PLUGIN_PANELS_MAX_TOTAL_BYTES} B（2 MiB）"
        )
    return total


def assemble_plugin_panel(plugin_root: Path, manifest: pm.Manifest, panel_id: str) -> dict[str, str]:
    """Locate ``panel_id`` on ``manifest``, enforce the 2 MiB plugin budget, and return ``{sha256, html}``."""
    target = next((panel for panel in manifest.panels if panel.id == panel_id), None)
    if target is None:
        raise PanelBundleError(f"插件 {manifest.id} 未声明面板: {panel_id!r}")
    check_plugin_panels_total_bytes(plugin_root, manifest, required_panel_id=target.id)
    return assemble_panel_bundle(plugin_root, target)


def check_panel_cross_refs(manifest: pm.Manifest) -> tuple[list[str], list[str]]:
    """V13: cross-check panel declarations against permissions, runtime, mcp_servers, mount_mode and tool visibility."""
    errors: list[str] = []
    warnings: list[str] = []
    perms = manifest.permissions
    mcp_by_id = {server.id: server for server in manifest.mcp_servers}
    panel_mcp_ids = {panel.mcp_server for panel in manifest.panels if panel.mcp_server}

    if manifest.panels and not perms.panel_open:
        errors.append("[V13] 声明 contributes.panels 时必须在 permissions.panel_open 中设为 true")

    for panel in manifest.panels:
        if panel.auto_open and not panel.trigger_tools:
            errors.append(f"[V13] 面板 {panel.id} 开启 auto_open 时必须声明 trigger_tools")
        if panel.rpc_backend == "plugin_rpc" and manifest.runtime is None:
            errors.append(f"[V13] 面板 {panel.id} 使用 plugin_rpc 后端时必须声明 runtime")
        if panel.mcp_server:
            server = mcp_by_id.get(panel.mcp_server)
            if server is None:
                errors.append(
                    f"[V13] 面板 {panel.id} 关联的 mcp_server ({panel.mcp_server!r}) 未在 contributes.mcp_servers 中声明"
                )
            else:
                if panel.rpc_backend == "mcp" and not server.panel_read_only_tools():
                    errors.append(
                        f"[V13] 面板 {panel.id} 使用 mcp 后端，但 {server.id}.tools 中没有对 panel 可见的只读工具（side_effect=read_only）"
                    )
                if server.tools:
                    tool_map = {tool.name: tool for tool in server.tools}
                    for trigger in panel.trigger_tools:
                        decl = tool_map.get(trigger)
                        if decl is None:
                            errors.append(
                                f"[V13] 面板 {panel.id} 的 trigger_tools 含 {trigger!r}，但未在 {server.id}.tools 中声明"
                            )
                        elif not decl.visible_to_model:
                            errors.append(
                                f"[V13] 面板 {panel.id} 的 trigger_tools 含 {trigger!r}，但 {server.id}.tools 未对其开放 model 可见性"
                            )

    for server in manifest.mcp_servers:
        if server.id in panel_mcp_ids:
            if server.mount_mode == "always":
                if server.eager_hint == "eager":
                    errors.append(
                        f"[V13] 面板关联的 MCP Server {server.id!r} 禁止同时设置 mount_mode=\"always\" 与 eager_hint=\"eager\""
                    )
                else:
                    warnings.append(
                        f"[V13] 面板关联的 MCP Server {server.id!r} 建议改为 mount_mode=\"on_demand\" 以按话题按需挂载"
                    )
        elif server.mount_mode == "on_demand":
            errors.append(f"[V13] MCP Server {server.id!r} 未关联任何面板，不能声明 mount_mode=\"on_demand\"")

    if (
        perms.topic_backend_steer
        and perms.network_hosts
        and pm.RISK_RANK[perms.risk_level] < pm.RISK_RANK["medium"]
    ):
        errors.append(
            "[V13] 同时声明 permissions.topic_backend_steer 与非空 network_hosts 时，permissions.risk_level 不能低于 medium"
        )
    return errors, warnings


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
