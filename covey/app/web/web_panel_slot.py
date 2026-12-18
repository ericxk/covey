"""插件面板槽 on the page (data contract v110, docs/web.md 「数据约定 v110：插件面板槽」), the Bridge's half.

A plugin may host a sandboxed panel beside a topic (``contributes.panels``, core/plugin_panel.py assembles its one-file
bundle; app/plugins/panel_events.py keeps the events its tools write). The page shows it from what is pushed here:

- per ordinary topic, the panels bound to it (``panel_refs`` of its topic item, ``PanelFeed.refs``): title, the bundle's
  sha256, the newest event's seq, summary and 注意;
- the events, ``panel_event`` items keyed ``<topic>:<plugin>:<panel>:<seq>`` (``event_item``), pushed as they are heard;
- each hosted panel's bundle, a ``panel_event`` item keyed ``bundle:<plugin>:<panel>`` (``bundle_item``).

Words the owner confirmed in a panel come back as a say with ``panel_origin`` (app/web/web_ops.py say): ``origin_of``
checks it, ``wrapped`` is what the topic's model gets, a ``<panel_action confirmed="user">`` block nothing inside can close.
"""
from __future__ import annotations

import dataclasses
import json
import math
import re
import threading
import time
from typing import Any

from covey.core import file_cache, plugin_manifest, web_sync

CATALOG_GAP = 5.0  # The panels' index (active-panels/INDEX.md, rebuilt on every plugin change) and the topics' bindings are stat'ed at most this often.
TOUCH_GAP = 5.0  # A topic is built again for its panels at most this often, unless a panel's summary, 注意 or turn moved.
PUSH_MOST = 50  # Events of one panel a push sends at most; the page keeps PANEL_EVENTS_KEPT and tells a gap (``truncated``).
RESTART_MOST = 32  # Events of one panel sent again by a new process (what the page took before is not known).
TOPIC_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")  # A topic key the event's sync key can carry (no colon).
SAY_EXCLUSIVE = ("room", "to", "target_room", "integrator", "quote", "files", "reuse_images", "from_activity")
ORIGIN_KEYS = frozenset({"plugin_id", "panel_id", "panel_title", "action", "proposal_id", "turn_key", "structured"})
_BLOCK_TAG = re.compile(r"<(\s*/?\s*panel_action)", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class Origin:
    """The panel a say came from (``SayPayload.panel_origin``) as checked: ``title`` is the manifest's (web_plugins
    panel_origin_title), never the page's."""

    plugin_id: str
    panel_id: str
    action: str
    structured: str  # Compact JSON of the panel's structured data, '' for none.
    title: str = ""

    def as_history(self) -> dict:
        """What the topic's history line keeps of it, and the page's turn shows (``TurnView.panel_origin``)."""
        return {"plugin_id": self.plugin_id, "panel_id": self.panel_id, "panel_title": self.title, "action": self.action}


def origin_of(payload) -> Origin:
    """A say's ``panel_origin``, checked as web/server's outbox checked it (workbench.panels.ts sayPanelOriginShape): only its
    keys, ids and action of their shapes, ``structured`` an object of at most PANEL_STRUCTURED_MAX_BYTES; and the say goes to
    its topic alone, with words and nothing else (SAY_EXCLUSIVE). ValueError, said to the page, otherwise."""
    raw = payload.get("panel_origin")
    if not isinstance(raw, dict) or set(raw) - ORIGIN_KEYS:
        raise ValueError("panel_origin 的形状不对")
    plugin_id, panel_id, action = (str(raw.get(name) or "") for name in ("plugin_id", "panel_id", "action"))
    if (not web_sync.PLUGIN_ID_RE.fullmatch(plugin_id) or not plugin_manifest.PANEL_ID_RE.fullmatch(panel_id)
            or not web_sync.PANEL_ACTION_RE.fullmatch(action)):
        raise ValueError("panel_origin 的插件、面板或动作不合法")
    structured = raw.get("structured")
    if structured is not None and not isinstance(structured, dict):
        raise ValueError("panel_origin.structured 要是对象")
    compact = json.dumps(structured, ensure_ascii=False, separators=(",", ":"), allow_nan=False) if structured else ""
    if len(compact.encode()) > web_sync.PANEL_STRUCTURED_MAX_BYTES or "\x00" in compact:
        raise ValueError(f"panel_origin.structured 超过 {web_sync.PANEL_STRUCTURED_MAX_BYTES} 字节或带了空字符")
    if any(payload.get(name) not in (None, "", False, [], {}) for name in SAY_EXCLUSIVE):
        raise ValueError("面板发来的话只发给它所在的话题，不能转给别人、拉协作或带附件")
    if not str(payload.get("text") or "").strip():
        raise ValueError("面板发来的话是空的")
    return Origin(plugin_id, panel_id, action, compact)


def wrapped(origin: Origin, text: str) -> str:
    """What the topic's model is sent for ``text`` the owner confirmed in a panel: a ``<panel_action>`` block naming the
    panel and its action, ``confirmed="user"`` (the page showed the words before they went), its structured data as compact
    JSON below. A ``<panel_action`` or ``</panel_action`` in the words is escaped to ``&lt;…``, and every ``<`` of the JSON
    to ``\\u003c``: nothing the panel or the words carry ends the block early or opens another."""
    attrs = f'plugin="{origin.plugin_id}" panel="{origin.panel_id}" action="{origin.action}"'  # Each matched a pattern with no quote.
    lines = [f'<panel_action {attrs} confirmed="user">', _BLOCK_TAG.sub(r"&lt;\1", text)]
    if origin.structured:
        lines += ["结构化数据：", origin.structured.replace("<", "\\u003c")]
    lines.append("</panel_action>")
    return "\n".join(lines)


def event_item(event: dict, payload_ref: dict | None = None) -> dict:
    """A panel event (app/plugins/panel_events.py) as its ``panel_event`` item: the fields the page keeps (web/server
    workbench.panels.ts panelEventOf), the payload or, for one sent up the upload channel, its ``payload_ref``."""
    topic, plugin, panel, seq = event["topic_key"], event["plugin_id"], event["panel_id"], int(event["seq"])
    data: dict[str, Any] = {"topic_key": topic, "plugin_id": plugin, "panel_id": panel, "seq": seq,
                            "kind": str(event.get("kind") or ""), "ts": int(event.get("ts") or time.time() * 1000)}
    for name in ("turn_key", "job_id", "call_id", "tool", "phase"):
        if event.get(name):
            data[name] = str(event[name])
    if payload_ref is not None:
        data["payload_ref"] = payload_ref
    elif event.get("payload") is not None:
        data["payload"] = event["payload"] if isinstance(event["payload"], dict) else {"value": event["payload"]}
    if event.get("truncated"):
        data["truncated"] = True
    if event.get("auto_open_requested"):
        data["auto_open"] = True
    if isinstance(event.get("summary"), dict):
        data["summary"] = {name: event["summary"][name] for name in ("text", "kpis", "attention") if name in event["summary"]}
    return web_sync.item("panel_event", f"{topic}:{plugin}:{panel}:{seq}", data)


def bundle_item(hosted: dict) -> dict:
    """A hosted panel's bundle (web_plugins hosted_panels) as its ``panel_event`` item ``bundle:<plugin>:<panel>``."""
    data = {"sha256": hosted["sha256"], "bytes": hosted["bytes"], "version": hosted["version"], "html": hosted["html"]}
    return web_sync.item("panel_event", f"bundle:{hosted['plugin_id']}:{hosted['panel_id']}", data)


class PanelFeed:
    """What WebSync pushes of the panels, shared by its threads: the collectors' topic builds (``refs``, ``stamp``), the panel
    events' listener (``heard``) and the quick look's push (WebSync.push_panels: ``bundles``, ``due``, ``took``). Its own
    lock guards its maps; a look at the plugins' files (``fresh``) is one thread's at a time, the others go on with the last."""

    def __init__(self, runtime, ops) -> None:
        self.runtime = runtime  # Its ``panel_events`` (app/plugins/panel_events.py PanelEventsService) once plugins started, and ``log``.
        self.ops = ops  # app/web/web_ops.py Ops: its ``web_plugins`` (hosted_panels, the plugins' paths), made when first used.
        self.lock, self.reading = threading.Lock(), threading.Lock()
        self.heard_seq = {}  # (topic, plugin, panel) -> the newest seq heard of it.
        self.pushed = {}  # (topic, plugin, panel) -> the newest seq the page took.
        self.gens = {}  # topic -> how often its refs moved: a part of its inputs (web_collect Collector.inputs).
        self.touched = {}  # (topic, plugin, panel) -> (monotonic time, its summary, 注意 and turn) when its topic was last built for it.
        self.catalog = {}  # (plugin, panel) -> its hosted dict (web_plugins hosted_panels) with ``item``, its bundle_item.
        self.catalog_gen = 0  # Moves when the catalog is read again: WebSync deletes the bundles no longer hosted then.
        self.bound = {}  # topic -> ((plugin, panel), ...) bound to it, as topic-bindings.json says.
        self.stamps = ("unread", "unread")  # (INDEX.md's, topic-bindings.json's) as last read; never a stamp before the first read.
        self.looked = -math.inf
        self.primed = False
        self.cut_logged = set()  # Topics whose refs were cut to PANEL_REFS_MOST, logged once a process.

    def fresh(self) -> None:
        """Read the hosted panels and the topics' bindings again when their files changed, CATALOG_GAP apart at most. A topic
        whose bound panels changed is built again (``gens``). Nothing while another thread reads them."""
        clock = time.monotonic()
        paths = getattr(getattr(self.runtime, "plugins", None), "paths", None)  # The live PluginManager's; none: no plugin runs.
        if paths is None or clock - self.looked < CATALOG_GAP or not self.reading.acquire(blocking=False):
            return
        try:
            self.looked = clock
            try:
                stamps = (file_cache.stamp(paths.active_panels_index_file), file_cache.stamp(paths.topic_bindings_file))
                if stamps == self.stamps:
                    return
                catalog = {(each["plugin_id"], each["panel_id"]): {**each, "item": bundle_item(each)}
                           for each in self.ops.web_plugins.hosted_panels()} if stamps[0] != self.stamps[0] else self.catalog
                bound = _bound(paths.topic_bindings_file)
            except (OSError, ValueError) as exc:  # The plugins' files: the panels stay as last read, the next look tries again.
                self.runtime.log(f"web panels not read again: {type(exc).__name__}: {exc}")
                return
            with self.lock:
                for topic in set(bound) | set(self.bound):
                    if bound.get(topic) != self.bound.get(topic) or catalog is not self.catalog:
                        self.gens[topic] = self.gens.get(topic, 0) + 1
                if catalog is not self.catalog:
                    self.catalog, self.catalog_gen = catalog, self.catalog_gen + 1
                self.bound, self.stamps = bound, stamps
        finally:
            self.reading.release()

    def stamp(self, topic):
        """What ``topic``'s panel refs are built from, for its inputs: None for a topic with no panel bound."""
        self.fresh()
        with self.lock:
            bound = self.bound.get(topic)
            return (self.gens.get(topic, 0), bound) if bound else None

    def refs(self, topic) -> list:
        """``topic``'s ``panel_refs`` (``PanelRefSummary``): each hosted panel bound to it, with what its events say (their
        newest seq, time, turn, summary and 注意), the latest first, PANEL_REFS_MOST at most."""
        self.fresh()
        with self.lock:
            hosted = [self.catalog[pair] for pair in self.bound.get(topic, ()) if pair in self.catalog]
        if not hosted:
            return []
        service = getattr(self.runtime, "panel_events", None)
        heard = {(ref["plugin_id"], ref["panel_id"]): ref for ref in (service.panel_refs(topic) if service is not None else ())}
        out = []
        for each in hosted:
            ref = heard.get((each["plugin_id"], each["panel_id"]), {})
            out.append({"plugin_id": each["plugin_id"], "panel_id": each["panel_id"], "title": each["title"],
                        "bundle_sha256": each["sha256"], "last_seq": int(ref.get("last_seq") or 0),
                        "updated_at": int(ref.get("updated_at") or 0),
                        **({"turn_key": ref["turn_key"]} if ref.get("turn_key") else {}),
                        **({"attention": True} if ref.get("attention") else {}),
                        **({"summary": ref["summary"]} if ref.get("summary") else {}),
                        **({"read_tools": each["read_tools"]} if each["read_tools"] else {})})
        out.sort(key=lambda ref: (-ref["updated_at"], ref["plugin_id"], ref["panel_id"]))
        if len(out) > web_sync.PANEL_REFS_MOST and topic not in self.cut_logged:
            self.cut_logged.add(topic)
            self.runtime.log(f"web panel refs of {topic[:12]}: {len(out)} panels bound, the page gets the newest "
                             f"{web_sync.PANEL_REFS_MOST}")
        return out[:web_sync.PANEL_REFS_MOST]

    def heard(self, event) -> str:
        """A panel event was written: noted for the push. Its topic when it should be built again for its refs now (its panel's
        first event since this process, its summary, 注意 or turn moved, or TOUCH_GAP since the last), else ''."""
        topic, plugin, panel = (str(event.get(name) or "") for name in ("topic_key", "plugin_id", "panel_id"))
        seq = event.get("seq")
        if not topic or not plugin or not panel or isinstance(seq, bool) or not isinstance(seq, int) or seq <= 0:
            return ""
        summary = event.get("summary") if isinstance(event.get("summary"), dict) else {}
        key, clock = (topic, plugin, panel), time.monotonic()
        with self.lock:
            self.heard_seq[key] = max(self.heard_seq.get(key, 0), seq)
            last = self.touched.get(key)
            look = (summary.get("text") or (last[1][0] if last else ""),
                    summary["attention"] if isinstance(summary.get("attention"), bool) else (last[1][1] if last else False),
                    str(event.get("turn_key") or ""))
            if last is not None and last[1] == look and clock - last[0] < TOUCH_GAP:
                return ""
            self.touched[key] = (clock, look)
            self.gens[topic] = self.gens.get(topic, 0) + 1
        return topic

    def prime(self) -> None:
        """Once a process: the panels bound to a topic with events on disk, each noted as heard up to its newest, so what the last
        process did not push goes (RESTART_MOST of each)."""
        service = getattr(self.runtime, "panel_events", None)
        if self.primed or service is None:
            return
        self.primed = True
        self.fresh()
        with self.lock:
            topics = list(self.bound)
        for topic in topics:
            for ref in service.panel_refs(topic):
                self.heard({"topic_key": topic, "plugin_id": ref["plugin_id"], "panel_id": ref["panel_id"],
                            "seq": int(ref.get("last_seq") or 0)})

    def bundles(self) -> tuple[int, list]:
        """(catalog_gen, the bundle items of every hosted panel)."""
        self.fresh()
        with self.lock:
            return self.catalog_gen, [each["item"] for each in self.catalog.values()]

    def due(self) -> list:
        """[((topic, plugin, panel), the seq after which its events go)] of the panels heard past what the page took."""
        with self.lock:
            return [(key, self.pushed.get(key, max(0, seq - RESTART_MOST))) for key, seq in self.heard_seq.items()
                    if seq > self.pushed.get(key, 0)]

    def took(self, key, seq) -> None:
        """The page took ``key``'s events up to ``seq``."""
        with self.lock:
            self.pushed[key] = max(self.pushed.get(key, 0), seq)


def _bound(path) -> dict:
    """topic -> ((plugin, panel), ...) of topic-bindings.json (core/plugin_inject.py read_topic_bindings reads one topic's): the
    panels each entry binds, entries with none left out."""
    raw = file_cache.read_object_cached(path, copy_result=False).get("bindings")
    out: dict[str, set] = {}
    for entry in raw.values() if isinstance(raw, dict) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get("panel_ids"), (list, tuple)):
            continue
        topic, plugin = str(entry.get("topic_id") or "").strip(), str(entry.get("plugin_id") or "").strip()
        panels = {panel.strip() for panel in entry["panel_ids"] if isinstance(panel, str) and panel.strip()}
        if topic and plugin and panels:
            out.setdefault(topic, set()).update((plugin, panel) for panel in panels)
    return {topic: tuple(sorted(pairs)) for topic, pairs in out.items()}
