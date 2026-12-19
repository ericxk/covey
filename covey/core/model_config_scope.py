"""Where a topic's Harness, model and budget come from (docs/projects.md 负责人用哪个 Harness), by its row's ``config_layer``
(core/butler.py Traits): three layers, read the way core/autonomy_scope.py reads 托管.

- ``global``: the owner's 管家和负责人 setting (main-thread.json, app/butler_harness.py configured), the butler's and every lead's
  that follows it.
- ``project``: a lead the owner gave its own (换配置 on its 专项卡 or on the web page, or the butler's call naming one for a new
  lead) keeps it, written in its topic.json (``OVERRIDE``), until the owner sets it to follow again (``clear``, 恢复跟随): a
  change of the butler's setting never writes over it (app/project/lead_harness.py follow).
- ``topic``: an ordinary topic's own topic.json, chosen when it was opened and by its own 换配置.

An older release kept a lead's own as the butler's setting of the time (``LEGACY``, ``lead_own``), and let it go once the setting
changed. Such a record still reads as its own while the setting is what it was then (``explicit``), and where the setting is not
at hand (a reader with no Harness apps, or the setting's Harness not enabled now): the next look of the project writes it in this
shape (``mark``), and one whose setting moved on since follows it, as it would have. Standard library only.
"""
from __future__ import annotations

import time

GLOBAL, PROJECT, TOPIC = "global", "project", "topic"
OVERRIDE = "model_override"  # topic.json of a lead given its own: {"at": when, "by": who}.
LEGACY = "lead_own"  # What an older release wrote there: the butler's setting when the lead was given its own.


def triple(data) -> tuple:
    """(harness, model, effort) of a topic.json (``harness_id``) or a setting shaped as app/butler_harness.py configured gives it."""
    return (str(data.get("harness_id", data.get("harness")) or ""), str(data.get("model") or ""), str(data.get("effort") or ""))


def explicit(data, butler=None) -> bool:
    """Whether the lead whose topic.json is ``data`` runs on its own rather than the butler's setting ``butler`` (the
    configured primary, {harness, model, effort}; None or {}: not at hand): ``OVERRIDE``, or an older release's ``LEGACY``
    while the setting is what it was then, or is not at hand. The one judgement every reader takes: the backups of the
    butler's setting (app/turns/scheduler_failover.py) leave such a lead alone, the 备用池 (core/worker_failover.py) takes it,
    the page says its layer (``source``)."""
    if isinstance(data.get(OVERRIDE), dict):
        return True
    legacy = data.get(LEGACY)
    return isinstance(legacy, dict) and (not butler or triple(legacy) == triple(butler))


def source(layer: str, data, butler=None) -> str:
    """The layer (GLOBAL, PROJECT or TOPIC) the binding of a topic whose row's ``config_layer`` is ``layer`` comes from,
    ``data`` its topic.json: the butler's is the setting itself, a lead's the setting unless it was given its own
    (``explicit`` against ``butler``), an ordinary topic's its own."""
    if layer == "global":
        return GLOBAL
    if layer == "project_override":
        return PROJECT if explicit(data, butler) else GLOBAL
    return TOPIC


def mark(data, by: str, now: float | None = None) -> None:
    """``data`` (a lead's topic.json, changed in place) says the owner gave it its own: ``OVERRIDE``, the older shape gone."""
    data[OVERRIDE] = {"at": time.time() if now is None else now, "by": str(by or "")}
    data.pop(LEGACY, None)


def clear(data) -> bool:
    """``data`` (a lead's topic.json, changed in place) follows the butler's setting again (恢复跟随); whether it had its own."""
    had = explicit(data)
    data.pop(OVERRIDE, None)
    data.pop(LEGACY, None)
    return had
