"""模型路由单一入口：把 (harness, model) 一次解析为通道类型、裸模型 ID、健康分桶与原生账号共享判定。

所有需要区分 Harness 原生账号、统一前缀网关、dsh 首选网关、Claude 透明中继、ACP 代理、
缺失网关或已下线供应商的模块都只调用 ``resolve_route``，不再各自拆前缀或手写 ``own_login``；
带已知格式前缀但没有启用网关的模型一律判为 ``missing_gateway``，绝不回落原生账号。
仅依赖标准库与 ``covey/core`` 下游配置模块，无环导入。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from covey.core import acp_agents, gateways, plugin_gateways, providers, same_account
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
AGY_3P_RE = re.compile(r"(?:claude|gpt|o1|o3|o4|codex|opus|sonnet|haiku)", re.I)
MISSING_GATEWAY_NOTICE = providers.MISSING_GATEWAY_NOTICE
MISSING_DSH_GATEWAY_NOTICE = (
    "没有配置给 dsh 用的模型网关（扩展的 GATEWAYS、harnesses.json 的 gateways 或已启用插件），"
    "DeepSeek Harness 不可用"
)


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
    def provider_id(self) -> str:
        """菜单与设置页使用的供应商短键；缺失或已下线路由返回空串。"""
        if self.kind in ("missing_gateway", "retired_provider"):
            return ""
        if self.kind == "native":
            return self.provider_key
        _head, sep, tail = self.provider_key.partition(":")
        return tail if sep else self.provider_key


def agy_account_group(state_dir, model: str) -> str:
    """解析 Antigravity 原生模型的额度子池分组（优先读取状态文件里的自定义分组，否则按名称判 3p / gemini）。"""
    name = str(model or "").strip()
    if state_dir is not None:
        saved = read_object(Path(state_dir) / AGY_ACCOUNTS_FOLDER / "state.json")
        groups = saved.get("groups") if isinstance(saved.get("groups"), dict) else {}
        if name and isinstance(groups.get(name), str) and groups[name].strip():
            return groups[name].strip()
    if name and AGY_3P_RE.search(name):
        return "3p"
    return "gemini"


def resolve_route(
    harness,
    model,
    *,
    native_models=(),
    state_dir=None,
    table=None,
    gateways_among=None,
    environ=None,
) -> ModelRoute:
    """按唯一规则解析 ``(harness, model)`` 的通道、裸模型 ID、观测分桶与原生账号共享判定。"""
    h = str(harness or "").strip()
    text = str(model or "").strip()
    native = native_models or ()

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
        dsh_gw = gateways.dsh_gateway() if gateways_among is None else next(iter(gateways_among), None)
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
        if table is not None:
            prov = providers.provider_of("acp", text, table=table)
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
        if slash and gateways.NAME.fullmatch(head) and text not in native:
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
            provider_key="acp",
            gateway=None,
            retired_name="",
            shares_native_account=False,
            account_group="",
            notice="",
        )

    has_slash = "/" in text
    gw = gateways.for_model(h, text, among=gateways_among) if h and text and (has_slash or gateways_among is not None) else None
    if gw is not None:
        # 只有静态声明（providers.PROVIDERS 或调用方传入的 table）会标 own_login=True，避免每次查网关都重算整表。
        lookup_table = providers.PROVIDERS if table is None else table
        prov = providers.provider_of(h, text, table=lookup_table)
        shares = bool(prov is not None and prov.prefix == gw.prefix and prov.own_login)
        if not shares and h in same_account.READERS:
            shares = gw.name in same_account.folded(h, environ)
        return ModelRoute(
            harness=h,
            model=text,
            kind="gateway",
            bare_model=text[len(gw.prefix):],
            provider_key=f"gateway:{gw.name}",
            gateway=gw,
            retired_name="",
            shares_native_account=shares,
            account_group=agy_account_group(state_dir, text) if h == "agy" and shares else "",
            notice="",
            prefix=gw.prefix,
        )

    if h == "claude" and has_slash:
        for relay in plugin_gateways.turn_relays():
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
            prov = next((p for p in providers.PROVIDERS if p.harness == h and not p.prefix), None)
            if prov is None:
                prov = providers.provider_of(h, text)
    if prov is not None and prov.prefix:
        shares = bool(prov.own_login)
        return ModelRoute(
            harness=h,
            model=text,
            kind="gateway",
            bare_model=text[len(prov.prefix):],
            provider_key=f"provider:{prov.key}",
            gateway=None,
            retired_name="",
            shares_native_account=shares,
            account_group=agy_account_group(state_dir, text) if h == "agy" and shares else "",
            notice="",
            prefix=prov.prefix,
        )

    head, slash, _rest = text.partition("/")
    if slash and gateways.NAME.fullmatch(head) and text not in native:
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
        provider_key=prov.key if prov is not None else h,
        gateway=None,
        retired_name="",
        shares_native_account=bool(h),
        account_group=agy_account_group(state_dir, text) if h == "agy" else "",
        notice="",
    )
