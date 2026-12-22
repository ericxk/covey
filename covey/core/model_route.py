"""模型路由单一入口：把 (harness, model) 一次解析为通道类型、裸模型 ID、健康分桶与原生账号共享判定。

所有需要区分 Harness 原生账号、统一前缀网关、dsh 首选网关、Claude 透明中继、ACP 代理、
缺失网关或已下线供应商的模块都只调用 ``resolve_route``，不再各自拆前缀或手写 ``own_login``；
带已知格式前缀但没有启用网关的模型一律判为 ``missing_gateway``，绝不回落原生账号。
仅依赖标准库与 ``covey/core`` 下游配置模块，无环导入。
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from covey.core import acp_agents, gateways, local_paths, plugin_gateways, providers, same_account
from covey.core.state import read_object

RouteKind = Literal[
    "native",            # Harness 原生账号（含 native_models 白名单内的模型与空默认模型）
    "gateway",           # 统一前缀网关（core/gateways.py）或扩展声明的带前缀供应商
    "dsh_gateway",       # dsh 首选网关（无前缀）
    "turn_relay",        # Claude 透明中继插件（core/plugin_gateways.py turn_relays）
    "acp_agent",         # ACP 代理插件（core/acp_agents.py）
    "missing_gateway",   # 带已知格式前缀 name/ 且不在 native_models、无启用网关，或 dsh 未配网关
    "retired_provider",  # 命中 providers.RETIRED_PREFIXES
]

AGY_ACCOUNTS_FOLDER = "agy-accounts"
# 按完整词/分段边界匹配第三方模型族，避免把 gemini-2.5-pro1 / gemini-nano3 / gemini-audio4 误判为 o1/o3/o4。
AGY_3P_RE = re.compile(
    r"(?:^|[-_.:/])(?:(?:claude|gpt|codex|opus|sonnet|haiku)(?:$|[-_.:/\d])|(?:o1|o3|o4)(?:$|[-_.:/]))",
    re.I,
)
MISSING_GATEWAY_NOTICE = providers.MISSING_GATEWAY_NOTICE
MISSING_DSH_GATEWAY_NOTICE = providers.MISSING_DSH_GATEWAY_NOTICE

_NATIVE_CACHE_LOCK = threading.Lock()
_NATIVE_CACHE: dict[str, tuple[tuple[int, int] | None, frozenset[str]]] = {}


@dataclass(frozen=True)
class ModelRoute:
    harness: str
    model: str
    kind: RouteKind
    bare_model: str
    provider_key: str
    gateway: gateways.Gateway | None
    retired_name: str
    shares_native_account: bool
    account_group: str
    notice: str
    prefix: str = ""

    @property
    def unavailable(self) -> bool:
        """哪里都跑不了的路由：供应商已下线，或带前缀却没有启用的网关。调用方一律明确拒发（``notice`` 说原因），
        不换成原生账号或原生默认模型。"""
        return self.kind in ("missing_gateway", "retired_provider")

    @property
    def provider_id(self) -> str:
        """菜单与设置页使用的供应商短键；缺失或已下线路由返回空串，Claude 透明中继归入 anthropic。"""
        if self.unavailable:
            return ""
        if self.kind == "turn_relay":
            return "anthropic"
        if self.kind == "native":
            return self.provider_key
        _head, sep, tail = self.provider_key.partition(":")
        return tail if sep else self.provider_key


def agy_heuristic_group(model: str) -> str:
    """按裸模型名词边界规则判定 Antigravity 额度分组（``3p`` 或 ``gemini``），供主链路与账号池共用。"""
    name = str(model or "").strip()
    return "3p" if name and AGY_3P_RE.search(name) else "gemini"


def agy_account_group(state_dir, model: str, bare_model: str = "") -> str:
    """解析 Antigravity 模型的额度子池分组：状态文件先查完整名再查裸名，启发式分组仅看裸名。"""
    full = str(model or "").strip()
    bare = str(bare_model or "").strip() or full
    if state_dir is not None:
        saved = read_object(Path(state_dir) / AGY_ACCOUNTS_FOLDER / "state.json")
        groups = saved.get("groups") if isinstance(saved.get("groups"), dict) else {}
        for candidate in (full, bare) if bare != full else (full,):
            if candidate and isinstance(groups.get(candidate), str) and groups[candidate].strip():
                return groups[candidate].strip()
    return agy_heuristic_group(bare)


def saved_native_models(harness: str, state_dir) -> frozenset[str]:
    """读取本地持久化的带斜杠原生模型白名单（如 Claude CLI 写入的 ``native-models/claude-gateway.json``）。"""
    if harness != "claude" or state_dir is None:
        return frozenset()
    path = local_paths.state_cache_file(state_dir, "native-models", "claude-gateway.json")
    return _slashed_models(path, lambda raw: raw.get("models") if isinstance(raw.get("models"), dict) else ())


def codex_native_models() -> frozenset[str]:
    """本机 Codex 账号目录（``$CODEX_HOME`` 或 ``~/.codex`` 下的 ``models_cache.json``，可见的条目）里带斜杠的模型：
    它们是 Codex 自己账号的模型，不是缺了网关的外部模型。和 backends/codex/bridge.py 发车时传的 ``native_models``
    同一份；设备上的话题由调用方自己传设备的目录。"""
    from covey.core.model_settings import codex_home

    def listed(raw):
        rows = raw.get("models")
        return [row.get("slug") for row in rows if isinstance(row, dict) and row.get("visibility") == "list"] \
            if isinstance(rows, list) else ()
    return _slashed_models(codex_home() / "models_cache.json", listed)


def _slashed_models(path: Path, listed) -> frozenset[str]:
    """``path`` 里 ``listed(内容)`` 列出的带斜杠模型 ID，按文件的修改时间和大小缓存：热路径每次只 stat 一下。"""
    key = str(path)
    try:
        info = os.stat(path)
        stamp: tuple[int, int] | None = (info.st_mtime_ns, info.st_size)
    except OSError:
        stamp = None
    with _NATIVE_CACHE_LOCK:
        hit = _NATIVE_CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
    found = frozenset() if stamp is None else frozenset(
        slug for slug in listed(read_object(path)) if isinstance(slug, str) and "/" in slug)
    with _NATIVE_CACHE_LOCK:
        if len(_NATIVE_CACHE) > 64:
            _NATIVE_CACHE.clear()
        _NATIVE_CACHE[key] = (stamp, found)
    return found


def resolve_route(
    harness,
    model,
    *,
    native_models=None,
    state_dir=None,
    table=None,
    gateways_among=None,
    relays=None,
    environ=None,
    kept=False,
) -> ModelRoute:
    """按唯一规则解析 ``(harness, model)`` 的通道、裸模型 ID、观测分桶与原生账号共享判定。

    ``native_models``：哪些带斜杠的模型是 Harness 自己账号的；不传时 Claude Code 读 ``state_dir`` 下的白名单
    （``saved_native_models``），Codex 读本机 Codex 账号目录（``codex_native_models``），别的 Harness 没有。

    ``kept``：网关是不是和 Harness 自己的登录同一个账号，只用上次完整读到的结果（core/same_account.py ``folded``），
    不再现读：现读可能要跑插件的适配器命令，热路径（app/availability.py 的 ``mode="fast"``）不能等。"""
    h = str(harness or "").strip()
    text = str(model or "").strip()
    has_slash = "/" in text
    if native_models is not None:
        native = native_models
    elif has_slash and h == "claude" and state_dir is not None:
        native = saved_native_models("claude", state_dir)
    elif has_slash and h == "codex":
        native = codex_native_models()
    else:
        native = ()

    for prefix, removed in providers.RETIRED_PREFIXES.items():
        if text.startswith(prefix):
            return ModelRoute(
                harness=h,
                model=text,
                kind="retired_provider",
                bare_model=text,
                provider_key=f"retired:{prefix.rstrip('/')}",
                gateway=None,
                retired_name=removed,
                shares_native_account=False,
                account_group="",
                notice=providers.retired_provider_notice(removed),
                prefix=prefix,
            )

    if h == "dsh":
        dsh_gw = (
            gateways.dsh_gateway()
            if gateways_among is None
            else next((g for g in gateways_among if "dsh" in g.harnesses), None)
        )
        if dsh_gw is not None:
            return ModelRoute(
                harness=h,
                model=text,
                kind="dsh_gateway",
                bare_model=text,
                provider_key=f"gateway:{dsh_gw.name}",
                gateway=dsh_gw,
                retired_name="",
                shares_native_account=False,
                account_group="",
                notice="",
            )
        return ModelRoute(
            harness=h,
            model=text,
            kind="missing_gateway",
            bare_model=text,
            provider_key="missing:dsh",
            gateway=None,
            retired_name="",
            shares_native_account=False,
            account_group="",
            notice=MISSING_DSH_GATEWAY_NOTICE,
        )

    if h == "acp":
        agent, bare = acp_agents.for_model(text)
        if agent is not None:
            return ModelRoute(
                harness=h,
                model=text,
                kind="acp_agent",
                bare_model=bare,
                provider_key=f"acp:{agent.name}",
                gateway=None,
                retired_name="",
                shares_native_account=False,
                account_group="",
                notice="",
                prefix=agent.prefix,
            )
        acp_table = providers.PROVIDERS if table is None else table
        prov = providers.provider_of("acp", text, table=acp_table)
        if prov is not None and prov.prefix:
            return ModelRoute(
                harness=h,
                model=text,
                kind="acp_agent",
                bare_model=text[len(prov.prefix):],
                provider_key=f"acp:{prov.key}",
                gateway=None,
                retired_name="",
                shares_native_account=False,
                account_group="",
                notice="",
                prefix=prov.prefix,
            )
        head, slash, _rest = text.partition("/")
        if slash and providers.PREFIX_HEAD.fullmatch(head) and text not in native:
            return ModelRoute(
                harness=h,
                model=text,
                kind="missing_gateway",
                bare_model=text,
                provider_key=f"missing:{head}",
                gateway=None,
                retired_name="",
                shares_native_account=False,
                account_group="",
                notice=MISSING_GATEWAY_NOTICE.format(model=text),
                prefix=f"{head}/",
            )
        return ModelRoute(
            harness=h,
            model=text,
            kind="native",
            bare_model=text,
            provider_key="",
            gateway=None,
            retired_name="",
            shares_native_account=False,
            account_group="",
            notice="",
        )

    gw = gateways.for_model(h, text, among=gateways_among) if h and text else None
    if gw is not None:
        bare = text[len(gw.prefix):]
        # 只有静态声明（providers.PROVIDERS 或调用方传入的 table）会标 own_login=True，避免每次查网关都重算整表。
        lookup_table = providers.PROVIDERS if table is None else table
        prov = providers.provider_of(h, text, table=lookup_table)
        shares = bool(prov is not None and prov.prefix == gw.prefix and prov.own_login)
        if not shares and h in same_account.READERS:
            shares = gw.name in same_account.folded(h, environ, kept)
        return ModelRoute(
            harness=h,
            model=text,
            kind="gateway",
            bare_model=bare,
            provider_key=f"gateway:{gw.name}",
            gateway=gw,
            retired_name="",
            shares_native_account=shares,
            account_group=agy_account_group(state_dir, text, bare_model=bare) if h == "agy" and shares else "",
            notice="",
            prefix=gw.prefix,
        )

    if h == "claude" and text:
        active_relays = relays if relays is not None else (plugin_gateways.turn_relays() if has_slash else ())
        for relay in active_relays:
            if relay.prefix and text.startswith(relay.prefix):
                return ModelRoute(
                    harness=h,
                    model=text,
                    kind="turn_relay",
                    bare_model=text[len(relay.prefix):],
                    provider_key=f"relay:{relay.name}",
                    gateway=None,
                    retired_name="",
                    shares_native_account=True,
                    account_group="",
                    notice="",
                    prefix=relay.prefix,
                )

    prov = None
    if h:
        if table is not None or has_slash:
            prov = providers.provider_of(h, text, table=table)
        else:
            prov = providers.provider_of(h, text, table=providers.PROVIDERS)
            if prov is None:
                prov = providers.provider_of(h, text)
    if prov is not None and prov.prefix:
        bare = text[len(prov.prefix):]
        shares = bool(prov.own_login)
        return ModelRoute(
            harness=h,
            model=text,
            kind="gateway",
            bare_model=bare,
            provider_key=f"provider:{prov.key}",
            gateway=None,
            retired_name="",
            shares_native_account=shares,
            account_group=agy_account_group(state_dir, text, bare_model=bare) if h == "agy" and shares else "",
            notice="",
            prefix=prov.prefix,
        )

    head, slash, _rest = text.partition("/")
    if slash and providers.PREFIX_HEAD.fullmatch(head) and text not in native:
        return ModelRoute(
            harness=h,
            model=text,
            kind="missing_gateway",
            bare_model=text,
            provider_key=f"missing:{head}",
            gateway=None,
            retired_name="",
            shares_native_account=False,
            account_group="",
            notice=MISSING_GATEWAY_NOTICE.format(model=text),
            prefix=f"{head}/",
        )

    return ModelRoute(
        harness=h,
        model=text,
        kind="native",
        bare_model=text,
        provider_key=prov.key if prov is not None else "",
        gateway=None,
        retired_name="",
        shares_native_account=prov is not None,
        account_group=agy_account_group(state_dir, text) if h == "agy" else "",
        notice="",
    )
