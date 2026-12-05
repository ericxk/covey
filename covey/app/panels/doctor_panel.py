"""The 设置 card's 诊断 tab (cards/doctor_card.py): what service/doctor.py finds of this deployment, in a few lines.

The tab's record is the 设置 card's (app/panels/settings_hub.py, app/menu_panel.py). The report is read when the card turns to the
tab or unfolds on it (``tab_fields``, after the click is acknowledged: it takes a few seconds, lark-cli's event status and
the hosting's own status command among them) and kept in the record as ``doctor`` (``summarize``: plain values, no command
output). The card shows that report and when it was read; another click on 诊断 folds the card, the next reads anew. The
owner's only, as every tab (a member's click is refused on the card). No buttons: nothing is changed and no model is called
(the Harness lines are the last probe's, as covey_doctor.py prints them without --probe-harnesses).

Under the report is the 能做什么 part (``about``, app/panels/about_panel.py AboutPanel; the 能做什么 tab is retired into this one,
cards/settings_hub.py RETIRED): what this deployment can do and what it lacks, read at each draw.
"""
from __future__ import annotations

import time

from covey.app.menu_panel import MenuPanel, hub_top
from covey.cards.doctor_card import doctor_card
from covey.cards.settings_hub import DOCTOR
from covey.core.process import service_key

OWNER_ONLY = '⚠️ 仅机器人的使用者可以看诊断。'
PERMISSION_LINES = 3
CUSTOM_LINES = 3  # Of the places Antigravity's custom agents are, kept for the card.
BASELINE_LINES = 3  # Of what agy's 中途汇报 configuration lacks, kept for the card.
INSTANCE_LINES = 3  # Of the bots of the root in each other's way, kept for the card.
CHECK_FIELDS = ('live', 'latest', 'bridge', 'count', 'blocked', 'error', 'checked_at', 'stale')
AUTO_FIELDS = ('at', 'day', 'state', 'why', 'tries', 'from', 'to', 'at_time')


def summarize(report, key, now) -> dict:
    """What the tab keeps of ``report`` (service/doctor.py diagnose): the Manager, the service whose key is ``key`` (this
    Bridge's state directory), start at boot, the Harness probes, how many other services the root has and what the bots of
    the root do to each other (``instances``, only when there is something)."""
    services = [row for row in report.get('services') or () if isinstance(row, dict)]
    mine = next((row for row in services if row.get('id') == key), None)
    manager = report.get('manager') if isinstance(report.get('manager'), dict) else None
    lag = manager.get('lag') if manager else None
    lag = round(lag, 1) if isinstance(lag, (int, float)) and not isinstance(lag, bool) else None
    boot = report.get('boot') if isinstance(report.get('boot'), dict) else {}
    probes = report.get('harness_probe') if isinstance(report.get('harness_probe'), dict) else {}
    data = {'checked_at': now, 'status': report.get('status'), 'runtime': report.get('runtime_status'),
            'manager': {'ok': lag is not None and lag < 120, 'lag': lag},
            'boot': {name: boot.get(name) for name in ('status', 'mode', 'autostart')},
            'harnesses': {name: {field: row.get(field) for field in ('ok', 'reason', 'advice', 'checked_at')}
                          for name, row in probes.items() if isinstance(row, dict)},
            'others': len(services) - (1 if mine else 0)}
    instances = report.get('instances') if isinstance(report.get('instances'), dict) else {}
    findings = [one for one in instances.get('findings') or () if isinstance(one, dict)]
    if findings:  # service/doctor.py instances_row: what is said, no command.
        data['instances'] = {'findings': [{'kind': str(one.get('kind') or ''), 'what': str(one.get('what') or '')}
                                          for one in findings[:INSTANCE_LINES]], 'count': len(findings)}
    if mine is not None:
        bridge = mine.get('bridge') if isinstance(mine.get('bridge'), dict) else {}
        connection = bridge.get('remote_connection') if isinstance(bridge.get('remote_connection'), dict) else {}
        events = mine.get('events') if isinstance(mine.get('events'), dict) else {}
        data['service'] = {'status': mine.get('status'), 'desired': mine.get('desired_state'), 'alive': mine.get('alive'),
                           'generation': mine.get('generation'), 'bridge': bridge.get('status'),
                           'connection': connection.get('status'), 'connected': events.get('owned_required_consumers'),
                           'dropped': int(events.get('dropped') or 0),
                           'permission_env': [str(line) for line in mine.get('permission_env') or ()][:PERMISSION_LINES],
                           'switches': [[str(pair[0]), str(pair[1])] for pair in mine.get('switches') or ()
                                        if isinstance(pair, (list, tuple)) and len(pair) == 2]}
        cleanup = mine.get('claude_cleanup') if isinstance(mine.get('claude_cleanup'), dict) else None
        if cleanup:
            data['claude_cleanup'] = {key: cleanup.get(key) for key in ('state', 'days', 'path', 'hint')}
        custom = mine.get('agy_custom_agents') if isinstance(mine.get('agy_custom_agents'), dict) else None
        if custom and custom.get('found'):  # Antigravity's custom agents (service/doctor.py agy_custom_row): where they are.
            data['agy_custom_agents'] = {'found': [str(line) for line in custom['found']][:CUSTOM_LINES],
                                         'count': len(custom['found']), 'advice': str(custom.get('advice') or '')}
        baseline = mine.get('agy_baseline') if isinstance(mine.get('agy_baseline'), dict) else None
        if baseline:  # agy's 中途汇报 rule and nudge hook (service/doctor.py agy_baseline_row): what lacks, or the hooks.
            problems = [str(line) for line in baseline.get('problems') or ()]
            data['agy_baseline'] = {'problems': problems[:BASELINE_LINES], 'count': len(problems),
                                    'hooks': [str(hook.get('name')) for hook in baseline.get('hooks') or ()
                                              if isinstance(hook, dict)][:BASELINE_LINES],
                                    'advice': str(baseline.get('advice') or '')}
        upgrade = mine.get('upgrade') if isinstance(mine.get('upgrade'), dict) else None
        if upgrade:  # How far behind and the daily automatic upgrade (service/doctor.py upgrade_row), plain values only.
            check = upgrade.get('check') if isinstance(upgrade.get('check'), dict) else None
            auto = upgrade.get('auto') if isinstance(upgrade.get('auto'), dict) else None
            data['upgrade'] = {'release': str(upgrade.get('release') or ''),
                               **({'check': {key: check.get(key) for key in CHECK_FIELDS}} if check else {}),
                               **({'auto': {key: auto.get(key) for key in AUTO_FIELDS if key in auto}} if auto else {})}
        ledger = mine.get('owner_ledger') if isinstance(mine.get('owner_ledger'), dict) else None
        if ledger:  # 等用户的账 and its 补发 (service/doctor.py ledger_row), plain values only.
            data['owner_ledger'] = {'checked_at': ledger.get('checked_at'), 'counts': dict(ledger.get('counts') or {}),
                                    'missing': len(ledger.get('missing') or ()), 'tries': int(ledger.get('tries') or 0),
                                    'ok': int(ledger.get('ok') or 0), 'failed': int(ledger.get('failed') or 0)}
        sync = mine.get('web_sync') if isinstance(mine.get('web_sync'), dict) else None
        if sync:  # Web workbench sync status (service/doctor.py web_sync_row), plain values only.
            problems = [p for p in sync.get('problems') or () if isinstance(p, dict)]
            data['web_sync'] = {
                'status': str(sync.get('status') or ''),
                'contract': sync.get('contract'),
                'problems': [{'what': str(p.get('what') or ''), 'level': str(p.get('level') or 'fault')}
                             for p in problems[:3]],
            }
    return data


def diagnose():
    """service/doctor.py's report of this machine's service root, events checked, no model called."""
    from covey.core.paths import service_root
    from covey.service.doctor import diagnose as run
    return run(service_root(), check_events=True, probe=False)


class DoctorPanel:
    def __init__(self, runtime, messenger, voice, *, report=diagnose, clock=time.time, about=None):
        """``report()``: service/doctor.py's diagnose (tests replace it); ``about``: the AboutPanel whose part is drawn
        under the report (none: the report alone)."""
        self.runtime, self.messenger, self.voice = runtime, messenger, voice
        self.about = about
        self.report, self.clock = report, clock
        self.menu = MenuPanel(self, 'doctor-panel', 'doctor-cards', 'doctor-card', tab=DOCTOR)

    def path(self, ctx, token):
        return self.menu.path(ctx, token)

    @staticmethod
    def tab_view(token):
        return {'token': token, 'revision': 1, 'hub': True}

    def tab_fields(self, ctx):
        """The report now, as the record keeps it (``doctor``); read before the record's lock."""
        started = time.monotonic()
        try:
            data = summarize(self.report(), service_key(ctx.state_dir), self.clock())
        except Exception as exc:  # noqa: BLE001 - a report that cannot be read is said on the card
            data = {'checked_at': self.clock(), 'error': type(exc).__name__}
        self.runtime.log(f"doctor tab read status={data.get('status') or data.get('error')} "
                         f"ms={round((time.monotonic() - started) * 1000)}")
        return {'doctor': data}

    def tab_card(self, ctx, token, record):
        return self.draw(token, record['view'], record, ctx)

    def tab_shown(self, ctx, token):
        self.runtime.log(f'doctor tab shown token={token[:8]}')

    def refuse(self, ctx, path, event):
        return self.menu.refuse(ctx, path, event, OWNER_ONLY, lambda view, record: self.draw(path.stem, view, record, ctx))

    def draw(self, token, view, record, ctx):
        below = self.about.elements(ctx) if self.about is not None else []
        return doctor_card(token, view, record.get('doctor') or {}, top=hub_top(DOCTOR, token, view), below=below)
