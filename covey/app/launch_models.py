"""Local launch choices; slow native catalog probes never run on card clicks."""
from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import NamedTuple

from covey.app import availability
from covey.core.harness import backend_capabilities, context_for_model
from covey.core.model_names import claude_version_name, readable_model
from covey.core import budgets, gates, gateways, plugin_cache, plugin_gateways
from covey.core.model_route import resolve_route
from covey.core.providers import menu_name, own_account, provider_of, providers
from covey.core.roster import NAMES
from covey.core.state import Unreadable, read_for_write, read_json, read_object, write_json

def spelled(text):
    return re.sub('[-_ ]+', ' ', text.lower())


def readable_name(model, name):
    """A name that only spells out its id (gpt 6 astra, ali-deepseek-v4.1-flash) reads like the Codex and
    Claude entries (GPT-6 Astra, DeepSeek V4.1 Flash); a name of its own (DeepSeek V4 Pro) is kept."""
    return readable_model(model) if spelled(name) == spelled(model) else name


def readable_names(models):
    return {model: {**row, 'display_name': readable_name(model, str(row.get('display_name') or model))}
            for model, row in models.items()}


def gateway_names(harness, models, *, table=None, among=None, relays=None):
    """Strip `` (<gateway.display>)`` from unified gateway entries for ``harness`` and humanize bare id names."""
    rows = {}
    resolved_table = providers() if table is None else table
    resolved_among = gateways.for_harness(harness) if among is None else among
    resolved_relays = (plugin_gateways.turn_relays() if harness == 'claude' else ()) if relays is None else relays
    for model, row in models.items():
        route = resolve_route(
            harness, model, table=resolved_table, gateways_among=resolved_among, relays=resolved_relays
        )
        gateway = route.gateway
        bare = route.bare_model if gateway is not None else model
        name = str(row.get('display_name') or bare)
        if gateway:
            name = name.removesuffix(f' ({gateway.display})')
        rows[model] = {**row, 'display_name': readable_name(bare, name) if (gateway or harness == 'codex') else name}
    return rows


def codex_names(models, *, table=None, among=None, relays=None):
    """Codex's models read like the others: its gateways' ones ("gpt-6-astra (Acme)") and its own ones that only spell
    out their id ("GPT-6-Luna", which reads oddly next to the same model from another gateway) as "GPT-6 Astra", "GPT-6 Luna"."""
    return gateway_names('codex', models, table=table, among=among)


def claude_names(models, *, table=None, among=None, relays=None):
    """Claude Code names a gateway's models "Claude Opus 5"; they read "Opus 5" like its own entries
    (Claude · Opus 5 next to Claude · Opus 5.5, not Claude · Claude Opus 5)."""
    rows = gateway_names('claude', models, table=table, among=among, relays=relays)
    return {model: {**row, 'display_name': str(row.get('display_name') or model).removeprefix('Claude ')}
            for model, row in rows.items()}


def agy_names(models, *, table=None, among=None, relays=None):
    """Antigravity gateway models strip their `` (<gateway.display>)`` suffix and humanize raw ids; native rows stay as-is."""
    return gateway_names('agy', models, table=table, among=among)


def catalog_changed(choice, live):
    """Whether a card's menu entry is gone from the live catalogue or offers other budgets there."""
    return not live or any(live.get(k) != choice.get(k) for k in ('levels', 'recommended', 'presets'))


def run_choice(choice, effort):
    """(model, effort) a menu entry starts with for a budget ('' the native default): a budget-preset model the
    preset of that budget, with that budget, so the runtime's exact preset check holds."""
    presets = choice.get('presets')
    if presets is None:
        return choice['model'], effort
    if effort not in presets:
        raise ValueError('该模型不支持此思考预算，可选：' + ' / '.join(choice['levels']))
    return presets[effort], (choice.get('run_efforts') or {}).get(effort, effort)


# The model selects' Harness blocks, the owner's most used first; a Harness not
# listed follows in roster order (an extension's Harness where its manifest puts it). The models a chat chose lately come before these blocks (app/launch/model_usage.py).
MENU_ORDER = ('claude',)


def harness_rank(name):
    return MENU_ORDER.index(name) if name in MENU_ORDER else len(MENU_ORDER) + (NAMES.index(name) if name in NAMES else len(NAMES))


def first_models(models, first):
    """``models`` with those ``first`` names (harnesses.json's ``models_first`` for the Harness) first, in that
    order, the rest as they were. A name is an entry's model id or one of its presets."""
    if not first:
        return models
    def rank(item):
        model, row = item
        names = {model, *(row.get('presets') or {}).values()}
        return next((i for i, name in enumerate(first) if name in names), len(first))
    return dict(sorted(models.items(), key=rank))


class CatalogFilter(NamedTuple):
    """How a Harness's cached catalog becomes its part of the menu (available_models)."""
    hidden: tuple = ()  # Model id prefixes never offered, matched on the id after any "<gateway>/" in front.
    live: object = None  # (models, app) → the models still served, or None.
    view: object = dict  # The catalog as the model selects show it, where its own names or order are not readable.

    def apply(self, models, app, *, table=None, among=None, relays=None):
        models = {model: row for model, row in models.items() if not model.rsplit('/', 1)[-1].startswith(self.hidden)}
        live_models = self.live(models, app) if self.live else models
        if self.view in (claude_names, codex_names, agy_names) and (table is not None or among is not None or relays is not None):
            return self.view(live_models, table=table, among=among, relays=relays)
        return self.view(live_models)


# Harness name → its catalog filter; a Harness not listed offers its catalog as it is, or as its backend says
# (``catalog_filter``). A model no route takes, a removed provider's among them, is ``_menu``'s to leave out. Claude offers Opus 5 and up, and Sonnet 5.5
# and Haiku 5.5 by their aliases sonnet and haiku (nothing below Opus 5): no
# claude-sonnet-*, claude-haiku-* or 4.x id, the older versions.
CATALOG_FILTERS = {
    'claude': CatalogFilter(hidden=('claude-sonnet-', 'claude-haiku-', 'claude-opus-4-'),
                            view=claude_names),
    'dsh': CatalogFilter(view=readable_names),
    'codex': CatalogFilter(view=codex_names),
    'agy': CatalogFilter(view=agy_names),
}


def catalog_filter(app):
    """How ``app``'s catalog becomes its part of the menu: CATALOG_FILTERS' entry for its Harness, else what its
    backend declares (``catalog_hidden``, ``catalog_live(models, state_dir)``, ``catalog_view(models)``; a backend
    must not import this module), else the catalog as it is."""
    known = CATALOG_FILTERS.get(app.spec.name)
    if known:
        return known
    backend = app.backend
    live = getattr(backend, 'catalog_live', None)
    state_dir = getattr(getattr(app.harness, 'context', None), 'state_dir', None)
    return CatalogFilter(hidden=tuple(getattr(backend, 'catalog_hidden', ())),
                         live=(lambda models, _app: live(models, state_dir)) if callable(live) else None,
                         view=getattr(backend, 'catalog_view', dict))


FRESH = 900  # Seconds a catalog its Harness last answered with is offered.
# A refresh that got no answer at all (RuntimeError: the Claude probe or a backend's helper timed out on a
# loaded machine, and the launch and 换配置 cards would lose both Harnesses for minutes) keeps the
# last answer offered this long after it; one answered without models (ValueError) does not.
KEEP_UNANSWERED = 3600


def _cached_gateway_model_ids(state_dir, gw, harness_name: str) -> set[str]:
    """Model ids a ready gateway's saved native-models cache currently offers to ``harness_name``."""
    from covey.core import local_paths

    if not gw or not availability.gateway_ready(gw, "preflight"):
        return set()
    proto, _bridged = gw.wire_for(harness_name)
    if not proto:
        return set()
    saved = read_object(local_paths.state_cache_file(state_dir, 'native-models', gw.name + '.json'))
    rows = saved.get('rows')
    if not isinstance(rows, list):
        return set()
    ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or row.get('hidden') or row.get('status') in ('deprecated', 'removed'):
            continue
        raw_id = row.get('id')
        if isinstance(raw_id, str) and raw_id.strip():
            mid = raw_id.strip()
        else:
            raw_slug = row.get('slug')
            mid = raw_slug.strip() if isinstance(raw_slug, str) and raw_slug.strip() else ''
        if not mid:
            continue
        listed = row.get('supported_protocols')
        named = [raw for raw in [row.get('protocol'), *(listed if isinstance(listed, list) else ())]
                 if isinstance(raw, str) and raw.strip()]
        if named:
            if proto not in {gateways.normalize_protocol(raw) for raw in named}:
                continue
        elif gw.protocol_mode == 'default':
            if gw.protocols and proto not in gw.protocols:
                continue
        else:
            continue
        ids.add(mid)
    return ids


# Over every read-and-write of a saved catalog in this process (``_prune_gateway_models``, ``prune_gone_models``,
# ``note_unanswered``) and the refresh's write of it: one that read the catalog before a refresh wrote never writes the
# older one back over it. Never held while a gateway's adapter runs: what needs one is read before.
_SAVED_LOCK = threading.Lock()


def _prune_gateway_models(ctx, harness_name: str) -> None:
    """Drop stale entries of emptied, unready or removed gateways from ``launch-models/<harness>.json``. The gateways'
    lists (their adapters may run) are read first, without the lock; the catalog is read again under it and written
    with its own ``updated_at`` (dropping entries verifies none), so a refresh that wrote meanwhile is neither written
    back over nor its entries given a new age. A model only that newer catalog has is kept unless no route takes it."""
    from covey.core import local_paths

    def saved_models():
        try:
            saved = read_for_write(local_paths.state_cache_file(ctx.state_dir, 'launch-models', harness_name + '.json'))
        except Unreadable:
            return None, None
        models = saved.get('models')
        return (saved, models) if isinstance(models, dict) and models else (None, None)

    models = saved_models()[1]
    if models is None:
        return
    claude_state = ctx.state_dir if harness_name == 'claude' else None
    if harness_name == 'dsh':
        live = _cached_gateway_model_ids(ctx.state_dir, gateways.dsh_gateway(), 'dsh')

        def keeps(model):
            return model in live
    else:
        routes = {model: resolve_route(harness_name, model, state_dir=claude_state) for model in models}
        live_by_gw: dict[str, set[str]] = {}
        for route in routes.values():
            if route.gateway is not None and route.gateway.name not in live_by_gw:
                live_by_gw[route.gateway.name] = _cached_gateway_model_ids(ctx.state_dir, route.gateway, harness_name)

        def keeps(model):
            route = routes.get(model) or resolve_route(harness_name, model, state_dir=claude_state, kept=True)
            if route.gateway is not None:
                return route.gateway.name not in live_by_gw or route.bare_model in live_by_gw[route.gateway.name]
            return not route.unavailable
    with _SAVED_LOCK:
        saved, models = saved_models()
        if models is None:
            return
        kept = {model: row for model, row in models.items() if keeps(model)}
        if kept != models:
            write_json(local_paths.state_cache_file(ctx.state_dir, 'launch-models', harness_name + '.json', for_write=True),
                       {**saved, 'models': kept}, ensure_ascii=False)


def prune_gone_models(state_dir) -> None:
    """Drop from every Harness's saved catalog (launch-models/<harness>.json: this machine's copy, else the older one under
    the state directory, which is only read) the models no route takes now (core/model_route.py ``unavailable``: a
    gateway whose plugin is gone, a retired provider), and mark it stale (``stale_at``): the gateways it was read against
    changed. The file moves, so the menus and the web page's parts built from it look again at once instead of at the
    next refresh, which writes it anew without the mark. Its ``updated_at`` stays: dropping entries verifies none. No
    gateway's adapter runs here (``kept`` routes): what a gateway that is still there offers is the refresh's to say."""
    from covey.core import local_paths

    folders = (local_paths.state_cache_dir(state_dir, 'launch-models', probe_write=False), Path(state_dir) / 'launch-models')
    names = sorted({path.stem for folder in folders if folder.is_dir() for path in folder.glob('*.json')})
    with _SAVED_LOCK:
        for name in names:
            try:
                saved = read_for_write(local_paths.state_cache_file(state_dir, 'launch-models', name + '.json'))
            except Unreadable:
                continue
            models = saved.get('models')
            if not isinstance(models, dict):
                continue
            claude_state = state_dir if name == 'claude' else None
            kept = {model: row for model, row in models.items()
                    if not resolve_route(name, model, state_dir=claude_state, kept=True).unavailable}
            try:
                write_json(local_paths.state_cache_file(state_dir, 'launch-models', name + '.json', for_write=True),
                           {**saved, 'models': kept, 'stale_at': time.time()}, ensure_ascii=False)
            except OSError as exc:  # The menus skip a gone model anyway (``_menu``); the next refresh writes it anew.
                logging.getLogger(__name__).warning('launch catalog of %s not pruned: %s', name, type(exc).__name__)


def on_gateway_plugins_changed(state_dir, plugin_id: str | None = None, paths=None) -> None:
    """What every change of a plugin's model gateways goes through (installed, enabled, disabled, upgraded, rolled back,
    its settings, key or login changed: app/plugins/manager.py ``_emit_lifecycle``; its ``gateways.dirty``: app/unified.py),
    ``plugin_id`` None for any plugin's: what was kept from before goes at once, not when its time is up. In order: the
    summary of its sealed secrets (core/plugin_catalog.py), its adapter's ``resolve`` answers (core/plugin_gateways.py,
    whose ``resolve_generation`` moves: the readiness and same-account answers worked out from them go too), every value
    built from plugin files (core/plugin_cache.py ``changed``), the gateways' kept readiness (app/availability.py) and,
    with a state directory, the 辅助模型's breaks (core/assist.py ``clear`` without the coolings: a login or a key that
    failed may pass now, and its 15 minutes would hold it back after the page said it is ready) and the models of
    gateways gone now from every saved catalog (``prune_gone_models``). ``paths``: the plugin manager's (where its
    secrets are), else the state directory's."""
    from covey.core import app_manifest, plugin_catalog
    from covey.core import assist as assist_records

    plugin_catalog.invalidate_secret_cache(paths if paths is not None else app_manifest.plugin_paths_for(state_dir), plugin_id)
    plugin_gateways.invalidate_resolve_cache(plugin_id)
    plugin_cache.changed()
    availability.invalidate_gateway_cache(plugin_id)
    if state_dir is not None:
        assist_records.clear(state_dir, cooling=False)
        prune_gone_models(state_dir)


_UNSET = object()


def refresh_catalog(app, ctx, background: bool = False):
    bg_refresh = getattr(app.backend, 'refresh_model_catalog_background', None) if background else None
    refresh = bg_refresh if callable(bg_refresh) else getattr(app.backend, 'refresh_model_catalog', None)
    try:
        catalog = refresh(ctx) if callable(refresh) else app.models.backend_model_catalog(ctx)
    except ValueError:
        _prune_gateway_models(ctx, app.spec.name)
        raise
    if not isinstance(catalog, dict):
        raise ValueError('模型目录暂不可用')
    clean = {}
    for model, row in catalog.items():
        if row.get('status') in ('deprecated', 'removed') or row.get('hidden'):
            continue
        # A level served by another provider (a budget preset) is that model, not
        # a budget of this one; offering it would pair the model with a foreign preset.
        levels = [r['effort'] for r in row.get('supported_reasoning_levels', [])
                  if isinstance(r.get('effort'), str) and r['effort'] and r.get('provider', model) == model]
        # Every budget a catalog maps a preset to, each the preset that serves it: a backend's catalog_view lists the model once.
        family = {r['effort']: r['provider'] for r in row.get('supported_reasoning_levels', [])
                  if isinstance(r.get('effort'), str) and r['effort'] and isinstance(r.get('provider'), str)}
        recommend = getattr(app.backend, 'recommended_reasoning_effort', None)
        recommendation = recommend(ctx, model, levels) if callable(recommend) else ''
        # Registered as core/budgets.py keeps them: ``levels`` from the lowest up, ``recommended`` the level a choice nobody
        # made starts at on every card, page and background call; ``default`` is the catalog's own, as it reported it.
        clean[model] = {'display_name': row.get('display_name') or model, **budgets.register(levels, recommendation),
                        'default': row.get('default_reasoning_level') or '', **({'family': family} if family else {}),
                        **({'resolved_model': row['resolved_model']} if row.get('resolved_model') else {}),
                        **({'override_pinned': True} if row.get('override_pinned') else {})}
    from covey.core import local_paths

    with _SAVED_LOCK:
        write_json(
            local_paths.state_cache_file(ctx.state_dir, 'launch-models', app.spec.name + '.json', for_write=True),
            {'updated_at': time.time(), 'models': clean},
            ensure_ascii=False,
        )
    return clean


SLOW_MENU = 0.2  # Seconds past which a model menu's build says where its time went, one line.


def available_models(topics, ctx):
    """Launchable models by route key in a fixed order: a block per Harness in MENU_ORDER, each in its
    catalog's order but the Harness's ``models_first`` (harnesses.json) ahead. The launch and 换配置 cards list
    them by the chat's recent use first (app/model_usage.ranked); models nobody chose lately keep this order.

    A task card, the web page's settings and every model select build it. ``providers()`` is worked out once for it, not
    for each entry: each asks the plugin cache for the gateways and the ACP agents (core/plugin_cache.py), and a menu of
    eighty-odd entries asked it hundreds of times. A build past SLOW_MENU logs how many Harnesses and entries it went
    through and what it asked of the plugin cache."""
    started = time.monotonic()
    with plugin_cache.tallied() as tally:
        result = _menu(topics, ctx, providers())
    spent = time.monotonic() - started
    if spent >= SLOW_MENU:
        topics.runtime.log(f'model menu built in {spent * 1000:.0f}ms: harnesses={len(topics.apps)} entries={len(result)} '
                           f'plugin_uses={tally.uses} stats={tally.stats} reused={tally.reused}')
    return result


def _menu(topics, ctx, table):
    result = {}
    all_gws = gateways.all_gateways()
    claude_relays = plugin_gateways.turn_relays()
    for name in sorted(list(topics.apps), key=harness_rank):
        app = topics.apps.get(name)
        if app is None:
            continue
        # A Harness with work modes offers them with each model, its default first.
        base_modes = {'work_modes': list(app.backend.work_modes)} if getattr(app.backend, 'work_modes', ()) else {}
        app_ctx = getattr(getattr(app, 'harness', None), 'context', None) or ctx
        cap_cache = {}
        harness_among = tuple(g for g in all_gws if name in g.harnesses)
        harness_relays = claude_relays if name == 'claude' else ()
        claude_state = ctx.state_dir if name == 'claude' else None
        try:
            from covey.core import local_paths
            cached = read_json(local_paths.state_cache_file(ctx.state_dir, 'launch-models', name + '.json'))
            # A failed background probe must not keep removed models forever; one that got no answer keeps the
            # last answer an hour (KEEP_UNANSWERED).
            keep = KEEP_UNANSWERED if cached.get('unanswered_at', 0) > cached['updated_at'] else FRESH
            if not 0 <= time.time() - cached['updated_at'] <= keep:
                continue
            models = catalog_filter(app).apply(
                cached['models'], app, table=table, among=harness_among, relays=harness_relays
            )
            models = first_models(models, (getattr(app.harness.context, 'options', None) or {}).get('models_first'))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue  # Only freshly verified native catalogs are launchable.
        for model, row in models.items():
            # The route is part of the model choice, never inferred from a name.
            resolved = resolve_route(
                name, model, state_dir=claude_state, table=table,
                gateways_among=harness_among, relays=harness_relays,
            )
            if resolved.unavailable:
                # Left in the saved catalog (``prune_gone_models`` drops it): nothing to launch, and no provider to list
                # it under (an empty one would be a second 自带).
                continue
            provider = provider_of(name, model, table)
            source = {'source': provider.name} if provider and provider.name else {}
            # The 换配置 card's Harness and provider selects group the entries by these (cards/switch_form.py).
            route = {'title': app.spec.title, 'provider': resolved.provider_id,
                     'provider_title': menu_name(provider, app.spec.title, table)}
            # Per-model context capabilities: ACP agents differ per provider prefix, while non-ACP Harnesses share one.
            cap_key = (name, resolved.prefix if name == 'acp' else '')
            capabilities = cap_cache.get(cap_key)
            if capabilities is None:
                model_ctx = context_for_model(app_ctx, model, state_dir=ctx.state_dir)
                capabilities = backend_capabilities(app.backend, model_ctx)
                cap_cache[cap_key] = capabilities
            model_modes = {**base_modes, 'ask_once': bool(capabilities.ask_once or gates.provided(capabilities, gates.ONE_SHOT))}
            if capabilities.bridge_tools:
                model_modes['bridge_tools'] = True
            if capabilities.compaction:
                model_modes['compaction'] = True
            result[name + ':' + model] = {**row, **source, 'harness': name, 'model': model,
                                          'label': model_label(app.spec.title, {**row, **source}), **route, **model_modes}
    return fold_same_account(result, table, state_dir=ctx.state_dir, all_gateways=all_gws, claude_relays=claude_relays)


def fold_same_account(result, table=None, state_dir=None, *, all_gateways=None, claude_relays=None):
    """``result`` with each Harness's own login shown once when another provider of it is the same account
    (core/providers.py ``own_account``, T786): the own login's entries a folded gateway offers too (by name) leave the menu, the others are listed
    under the gateway, so the provider select has one entry for the account. Their ids are unchanged: they still run on the
    Harness's own login, which is that account; a topic on one runs as before. ``table``: core/providers.py ``providers()``
    as the menu worked it out."""
    table = providers() if table is None else table
    among = gateways.all_gateways() if all_gateways is None else all_gateways
    relays = plugin_gateways.turn_relays() if claude_relays is None else claude_relays
    for name in {entry['harness'] for entry in result.values()}:
        names = own_account(name, table=table)
        if not names:
            continue
        theirs = [entry for entry in result.values() if entry['harness'] == name and entry.get('provider') in names]
        if not theirs:
            continue
        harness_among = tuple(g for g in among if name in g.harnesses)
        harness_relays = relays if name == 'claude' else ()
        claude_state = state_dir if name == 'claude' else None
        offered = {gateway_free(str(entry.get('display_name') or ''), among) for entry in theirs}
        first = theirs[0]
        for key, entry in list(result.items()):
            if (entry['harness'] != name
                    or resolve_route(
                        name, entry['model'], state_dir=claude_state, table=table,
                        gateways_among=harness_among, relays=harness_relays,
                    ).kind != 'native'):
                continue  # Another Harness's, or a gateway's.
            if gateway_free(str(entry.get('display_name') or ''), among) in offered:
                del result[key]
                continue
            moved = {**entry, 'provider': first['provider'], 'provider_title': first['provider_title'],
                     'source': first.get('source') or first['provider_title']}
            result[key] = {**moved, 'label': model_label(str(entry.get('title') or name), moved)}
    return result


def model_label(title, row):
    """A model as every model select, receipt and task card names it: Harness · provider · model, the Harness's
    own provider left out (Codex · Acme · GPT-6 Astra, Claude · Opus 5.5; core/providers.py). What tells two apart
    comes before the model's name, as a topic's side panel shows only about 20 characters of an
    option."""
    return ' · '.join([title, *([str(row['source'])] if row.get('source') else []), str(row['display_name'])])


def provider_name(choices, harness, model):
    """The provider as ``model_label`` names it between the Harness and the model (Codex · Acme · GPT-6 Astra's Acme), so the
    web page names a topic's model the way the selects do: its menu entry's ``source``, else, for a model the menu does not
    list (a catalog not read yet, a budget preset's id), the provider its prefix names. '' for the Harness's own provider."""
    entry = choices.get(f'{harness}:{model}')
    if entry is not None:
        return str(entry.get('source') or '')
    provider = provider_of(harness, model)
    return provider.name if provider else ''


def gateway_free(name, among=None):
    """``name`` without a gateway's " (display name)" suffix; ``among``: ``gateways.all_gateways()`` looked up once by a
    caller freeing many names."""
    return next((name.removesuffix(f' ({g.display})') for g in (gateways.all_gateways() if among is None else among)
                 if name.endswith(f' ({g.display})')), name)


def shown_model(state_dir, harness, model):
    """How the answer card's 输入 names the model ``model`` (an id a backend reported it ran, such as Claude's
    claude-opus-5-5[1m]) of the Harness ``harness``: its cached catalog's name (the launch card's), else Claude's
    family and version (Opus 5.5), else the id; "" without one. Reads the cache only, never asks the backend."""
    model = str(model or "").strip()
    if not model:
        return ""
    from covey.core import local_paths

    bare = re.sub(r"\[[^\]]*\]$", "", model)
    rows = read_object(local_paths.state_cache_file(state_dir, 'launch-models', str(harness) + '.json')).get('models')
    rows = rows if isinstance(rows, dict) else {}
    for key in (model, bare):
        row = rows.get(key)
        if isinstance(row, dict) and row.get('display_name'):
            return gateway_free(str(row['display_name']).removeprefix('Claude '))
    if claude_name := claude_version_name(bare):
        return claude_name
    return bare.rsplit('/', 1)[-1]


def note_unanswered(ctx, name):
    """Mark ``name``'s cached catalog as not renewed for want of an answer: offered on (KEEP_UNANSWERED)."""
    from covey.core import local_paths

    path = local_paths.state_cache_file(ctx.state_dir, 'launch-models', name + '.json', for_write=True)
    with _SAVED_LOCK:
        if not path.exists():
            legacy = ctx.state_dir / 'launch-models' / (name + '.json')
            cached = read_object(legacy)
        else:
            cached = read_object(path)
        if 'updated_at' in cached:
            write_json(path, {**cached, 'unanswered_at': time.time()}, ensure_ascii=False)


def refresh_once(topics, app, ctx):
    """One background refresh of ``app``'s catalog; a failure is logged with its reason, none while the Bridge
    stops (its helper dies with it: <Backend>Catalog_helper_failed). An unexpected one is
    logged too: raised, it would end the refresh and the Harness would leave the launch card until a restart."""
    skip = getattr(app.backend, 'catalog_refresh_skip', None)
    if callable(skip) and skip(ctx):
        fp = _safe_fingerprint(app, ctx)
        if getattr(app, '_catalog_skipped_fp', _UNSET) != fp:
            _prune_gateway_models(ctx, app.spec.name)
            app._catalog_skipped_fp = fp
        return
    if getattr(app, '_catalog_skipped_fp', _UNSET) is not _UNSET:
        app._catalog_skipped_fp = _UNSET
    try:
        refresh_catalog(app, ctx, background=True)
    except Exception as exc:
        if topics.runtime.shutdown.is_set():
            return
        if isinstance(exc, RuntimeError):
            note_unanswered(ctx, app.spec.name)
        topics.runtime.log(f'launch catalog unavailable harness={app.spec.name} error={type(exc).__name__} '
                           f'detail={" ".join(str(exc).split())[:80]}')


CATALOG_REFRESH_SECONDS = 300
FINGERPRINT_POLL_SECONDS = 5
FINGERPRINT_MIN_GAP = 10.0
SELF_HEAL_COOLDOWN = 60.0


def _safe_fingerprint(app, ctx):
    probe = getattr(app.backend, 'catalog_fingerprint', None)
    if not callable(probe):
        return None
    try:
        return probe(ctx)
    except Exception as exc:  # noqa: BLE001 - fingerprint failure falls back to timed polling
        logging.getLogger(__name__).warning('catalog fingerprint check failed harness=%s: %s', app.spec.name, exc)
        return None


def _wait_for_next_refresh(topics, name, app, ctx, last_fp, last_at: float) -> bool:
    """Wait up to CATALOG_REFRESH_SECONDS; wake early when ``catalog_fingerprint`` changes. Returns True on stop."""
    probe = getattr(app.backend, 'catalog_fingerprint', None)
    if not callable(probe):
        return topics.runtime.shutdown.wait(CATALOG_REFRESH_SECONDS)
    deadline = time.monotonic() + CATALOG_REFRESH_SECONDS
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if topics.runtime.shutdown.wait(min(FINGERPRINT_POLL_SECONDS, remaining)):
            return True
        if topics.apps.get(name) is not app:
            return True
        if time.monotonic() - last_at < FINGERPRINT_MIN_GAP:
            continue
        current = _safe_fingerprint(app, ctx)
        if current is not None and current != last_fp:
            topics.runtime.log(f'launch catalog fingerprint changed harness={name}; refreshing early')
            return False


def ensure_catalog_refresh(topics, name, app, trigger_now=True):
    """Ensure a background refresh loop runs for ``app`` and optionally trigger an immediate refresh."""
    ctx = app.harness.context
    if ctx is None:
        return
    if getattr(app, '_catalog_refresh_topics', None) is not topics:
        app._catalog_refresh_topics = topics

        def refresh():
            while not topics.runtime.shutdown.is_set() and topics.apps.get(name) is app:
                refresh_once(topics, app, ctx)
                last_at = time.monotonic()
                last_fp = _safe_fingerprint(app, ctx)
                if _wait_for_next_refresh(topics, name, app, ctx, last_fp, last_at):
                    break

        threading.Thread(target=refresh, daemon=True).start()
        return
    if trigger_now:
        threading.Thread(target=refresh_once, args=(topics, app, ctx), daemon=True).start()


def refresh_if_missing(topics, name: str, model: str) -> bool:
    """Trigger an immediate background refresh when a turn succeeds on a model missing from the saved cache."""
    model = str(model or '').strip()
    if not name or not model or topics.runtime.shutdown.is_set():
        return False
    app = topics.apps.get(name)
    if app is None or getattr(app, '_catalog_refresh_topics', None) is not topics:
        return False
    ctx = getattr(getattr(app, 'harness', None), 'context', None)
    if ctx is None or not getattr(ctx, 'state_dir', None):
        return False
    from covey.core import local_paths

    saved = read_object(local_paths.state_cache_file(ctx.state_dir, 'launch-models', f'{name}.json')).get('models')
    bare = re.sub(r'\[[^\]]*\]$', '', model)
    if isinstance(saved, dict) and (
        model in saved
        or bare in saved
        or any(isinstance(row, dict) and isinstance(row.get('family'), dict) and model in row['family'].values()
               for row in saved.values())
    ):
        return False
    now = time.monotonic()
    last = float(getattr(app, '_catalog_self_heal_at', 0.0) or 0.0)
    if last and now - last < SELF_HEAL_COOLDOWN:
        return False
    app._catalog_self_heal_at = now
    ensure_catalog_refresh(topics, name, app, trigger_now=True)
    topics.runtime.log(f'launch catalog missing working model harness={name} model={model}; refreshing')
    return True


def start_catalog_refresh(topics):
    for name, app in list(topics.apps.items()):
        ensure_catalog_refresh(topics, name, app, trigger_now=False)
