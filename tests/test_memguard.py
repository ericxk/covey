"""The memory watchdog (service/memguard.py) and the Bridge's sending of its alerts (app/panels/memguard_alerts.py).

Only processes named mgt-* are in the rules' scope (only_comms), so the low test thresholds never touch real
work; the rg wrapper is exercised on a copy of an rg binary, never on the installed one.
"""
from __future__ import annotations

import collections
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from support import exec_tempdir
from support.memguard import GuardCase, alive
from support.processes import leftover_check

from covey.app.panels import memguard_alerts, pins
from covey.app.panels.memguard_alerts import MemguardAlerts
from covey.core.jobs import upsert_job_record
from covey.service import memguard

setUpModule, tearDownModule = leftover_check(timeout=5)
HOLD = ('import sys, time; n = int(sys.argv[1]) << 20; a = bytearray(n); '
        'a[::4096] = b"x" * len(range(0, n, 4096)); time.sleep(float(sys.argv[2]))')
SLEEP = 'import time; time.sleep(60)'


def limits(pid):
    out = {}
    for line in (memguard.read_text(f'/proc/{pid}/limits') or '').splitlines()[1:]:
        out[line[:26].strip()] = line[26:].split()[0] if line[26:].split() else None
    return out


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []



class RuleTests(GuardCase):
    def test_runaway_and_orphaned_searches_are_ended_and_everything_else_only_reported(self):
        config, data = self.config()
        marked = {**os.environ, memguard.TASK_DIR_ENV: '/state/runs/om_task'}
        search = self.start([self.prog('mgt-rg'), '-c', HOLD, '120', '60'], marked)
        big = self.start([self.prog('mgt-bigpy'), '-c', HOLD, '120', '60'])
        orphans = {name: self.spawn(*args) for name, args in (
            ('no_reader', ('pipe', self.prog('mgt-rg'), SLEEP)),
            ('reader', ('reader', self.prog('mgt-rg'), SLEEP)),
            ('find_exec', ('pipe', self.prog('mgt-find'), SLEEP, '-exec')),
            ('file', ('file', self.prog('mgt-rg'), SLEEP, str(self.run_dir / 'orphan-stdout.txt'))),
            ('chain', ('chain', self.prog('mgt-rg'), SLEEP)))}
        time.sleep(1)
        self.assertTrue(all(memguard.proc_stat(o['pid'])['ppid'] == 1 for o in orphans.values()))

        beat = self.run_worker(config, 7)

        self.assertEqual((beat['errors'], beat['kill_enabled']), (0, True), beat.get('last_error'))
        self.assertEqual(search.wait(5), -signal.SIGKILL)
        self.assertIsNone(big.poll())  # Over its alert level, never signalled.
        self.assertFalse(alive(orphans['no_reader']['pid']))
        for name in ('reader', 'find_exec', 'file'):
            self.assertTrue(alive(orphans[name]['pid']), name)
        self.assertTrue(alive(orphans['chain']['pid']) and alive(orphans['chain']['reader']))
        events = read_jsonl(data / 'events.jsonl')
        self.assertEqual(sorted((e['rule'], e['pid']) for e in events if e['kind'] == 'kill'),
                         sorted([('search_rss', search.pid), ('orphan', orphans['no_reader']['pid'])]))
        alerts = {}
        for path in (data / 'outbox').glob('*.json'):
            alert = json.loads(path.read_text())
            alerts.setdefault(alert['rule'], []).append(alert)
        expected = {'search_rss', 'orphan', 'big_process', 'container', 'long_search'}
        if memguard.cg_ratio(memguard.read_cgroup()) is None:
            expected.discard('container')  # No memory limit to take a ratio of (a CI runner): the rule cannot fire.
        self.assertEqual({rule for rule in alerts}, expected)
        [killed] = alerts['search_rss']
        self.assertEqual((killed['pid'], killed['task_dir']), (search.pid, '/state/runs/om_task'))
        self.assertIn('【内存看门狗】已终止失控搜索进程（killed）', killed['text'])
        self.assertEqual([a['task_dir'] for a in alerts['big_process']], [None])
        self.assertEqual(len(read_jsonl(data / 'alerts.jsonl')), sum(map(len, alerts.values())))
        capture = json.loads(Path(next(e['capture'] for e in events if e['kind'] == 'kill'
                                       and e['pid'] == search.pid)).read_text())
        self.assertEqual(capture['kill']['result'], 'killed')
        self.assertTrue(capture['threads'] and capture['fds']['items'] and capture['ancestors'])
        self.assertNotIn(memguard.TASK_DIR_ENV, json.dumps(capture))  # The environment is not kept.
        self.assertTrue((data / 'status.json').exists())

    def test_without_kill_enabled_a_runaway_search_is_only_reported(self):
        config, data = self.config(kill_enabled=False, container_alert_ratio=2.0)
        search = self.start([self.prog('mgt-rg'), '-c', HOLD, '120', '60'])

        beat = self.run_worker(config, 2)

        self.assertFalse(beat['kill_enabled'])
        self.assertIsNone(search.poll())
        [alert] = [json.loads(p.read_text()) for p in (data / 'outbox').glob('*.json')]
        self.assertTrue(alert['text'].startswith('【内存看门狗】发现失控搜索进程，没有终止（本机没有开启终止）'))
        self.assertEqual([e['result'] for e in read_jsonl(data / 'events.jsonl') if e['kind'] == 'kill'],
                         ['not_enabled'])

    def test_thresholds_scale_with_the_container_unless_set(self):
        cfg = {**memguard.DEFAULTS}
        self.assertEqual(memguard.thresholds(cfg, 230 << 30), (8243, [32972, 65945, 131891]))
        self.assertEqual(memguard.thresholds(cfg, 16 << 30), (1024, [2293, 4587, 9175]))
        self.assertEqual(memguard.thresholds(cfg, 1 << 62), (8192, [32768, 65536, 131072]))  # No limit.
        cfg.update(search_kill_mib=8192, alert_levels_mib=[65536, 32768])
        self.assertEqual(memguard.thresholds(cfg, 16 << 30), (8192, [32768, 65536]))
        self.assertEqual(memguard.group_threshold_mib(cfg, 230 << 30), 65945)
        self.assertEqual(memguard.group_threshold_mib(cfg, 16 << 30), 4587)
        self.assertEqual(memguard.group_threshold_mib(cfg, 1 << 62), 65536)
        cfg['group_kill_mib'] = 32768
        self.assertEqual(memguard.group_threshold_mib(cfg, 230 << 30), 32768)

    def test_group_rss_reaps_small_target_swarm_while_preserving_whitelisted_process(self):
        git_bin = Path(self.bin.name) / 'mgt-git'
        git_bin.symlink_to(sys.executable)
        config, data = self.config(
            only_comms=['mgt-git'],
            search_names=['mgt-rg'],
            search_kill_mib=500,
            group_kill_mib=80,
            group_min_procs=3,
            group_target_comms=['mgt-git'],
            group_protected_cmd_patterns=['keep_resident_marker'],
            group_cooldown_seconds=60,
            container_alert_ratio=2.0,
        )
        marked = {**os.environ, memguard.TASK_DIR_ENV: '/state/runs/om_swarm'}
        swarm = [self.start([str(git_bin), '-c', HOLD, '35', '60'], marked) for _ in range(3)]
        protected_code = HOLD + '  # keep_resident_marker'
        guarded = self.start([str(git_bin), '-c', protected_code, '35', '60'])
        time.sleep(0.8)

        beat = self.run_worker(config, 3)

        self.assertEqual(beat['errors'], 0, beat.get('last_error'))
        for p in swarm:
            self.assertEqual(p.wait(5), -signal.SIGKILL)
        self.assertIsNone(guarded.poll(), 'whitelisted process must never be killed by group_rss')
        kills = [e for e in read_jsonl(data / 'events.jsonl') if e['rule'] == 'group_rss']
        self.assertEqual(len(kills), 1)
        self.assertEqual((kills[0]['group_by'], kills[0]['group_key'], kills[0]['killed'], kills[0]['skipped_protected']),
                         ('comm', 'mgt-git', 3, 1))
        alerts = [json.loads(p.read_text()) for p in (data / 'outbox').glob('*.json')
                  if json.loads(p.read_text())['rule'] == 'group_rss']
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['task_dir'], '/state/runs/om_swarm')
        self.assertIn('已按进程群终止失控小进程群', alerts[0]['text'])
        self.assertIn('跳过 1 个白名单进程', alerts[0]['text'])

    def test_group_rss_alerts_only_on_non_target_swarm_below_emergency_ratio(self):
        worker_bin = Path(self.bin.name) / 'mgt-worker'
        worker_bin.symlink_to(sys.executable)
        config, data = self.config(
            only_comms=['mgt-worker'],
            search_names=['mgt-rg'],
            search_kill_mib=500,
            group_kill_mib=80,
            group_min_procs=3,
            group_target_comms=['mgt-git'],
            group_emergency_container_ratio=2.0,
            container_alert_ratio=2.0,
        )
        swarm = [self.start([str(worker_bin), '-c', HOLD, '35', '60']) for _ in range(3)]
        time.sleep(0.8)

        beat = self.run_worker(config, 2.5)

        self.assertEqual(beat['errors'], 0, beat.get('last_error'))
        for p in swarm:
            self.assertIsNone(p.poll(), 'non-target swarm below emergency container ratio must only alert')
        evs = [e for e in read_jsonl(data / 'events.jsonl') if e['rule'] == 'group_rss']
        self.assertEqual(len(evs), 1)
        self.assertEqual((evs[0]['kind'], evs[0]['result'], evs[0]['killed']), ('alert', 'alert_only', 0))


def plain_rg():
    """An rg binary to copy: Codex's, the binary behind its wrapper when there is one, or rg on PATH."""
    for candidate in (memguard.codex_rg(), shutil.which('rg')):
        if candidate is None:
            continue
        candidate = Path(candidate).resolve()
        if memguard.rg_state(candidate) == 'wrapped':
            candidate = candidate.parent / '.real' / 'rg'
        if memguard.rg_state(candidate) == 'elf':
            return candidate
    return None


@unittest.skipIf(plain_rg() is None, 'no rg binary on this machine')
class WrapperTests(unittest.TestCase):
    def setUp(self):
        self.folder = exec_tempdir()
        self.addCleanup(self.folder.cleanup)
        self.rg = Path(self.folder.name) / 'codex-path' / 'rg'
        self.rg.parent.mkdir()
        shutil.copy2(plain_rg(), self.rg)
        self.files = Path(self.folder.name) / 'files'
        (self.files / 'many').mkdir(parents=True)
        (self.files / 'a.txt').write_text('hello world\n')
        for n in range(50):
            (self.files / 'many' / f'f{n}.txt').write_text('x\n')

    def rg_run(self, *args, **env):
        return subprocess.run([str(self.rg), *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, cwd=self.files,
                              env={**os.environ, **env})

    def held(self, **env):
        """An rg reading its stdin: (its limits, its name), then it is ended."""
        proc = subprocess.Popen([str(self.rg), 'zzz'], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env={**os.environ, **env})
        try:
            time.sleep(0.3)
            return limits(proc.pid), (memguard.proc_stat(proc.pid) or {}).get('comm')
        finally:
            proc.stdin.close()
            proc.wait(10)

    def test_the_wrapper_caps_rg_without_changing_how_it_behaves(self):
        self.assertEqual(memguard.rg_install(self.rg, 4096)['result'], 'installed')
        self.assertEqual(memguard.rg_state(self.rg), 'wrapped')
        self.assertIn(b'ripgrep', self.rg_run('--version').stdout)
        self.assertEqual([self.rg_run(*args).returncode for args in (('-l', 'hello', '.'), ('-l', 'nomatch_x', '.'), ('(', '.'))],
                         [0, 1, 2])
        cap, name = self.held()
        self.assertEqual((cap['Max address space'], name), (str(4096 << 20), 'rg'))
        # The host's core_pattern is a pipe, which ignores a zero limit: only one byte stops the dump.
        if Path('/usr/bin/prlimit').exists():
            self.assertEqual(cap['Max core file size'], '1')
        aborted = self.rg_run('--files', '.', RG_GUARD_AS_MIB='64')
        self.assertEqual(aborted.returncode, -signal.SIGABRT)
        self.assertIn(b'memory allocation', aborted.stderr)
        self.assertEqual(self.held(RG_GUARD_AS_MIB='0')[0]['Max address space'], 'unlimited')
        started = time.monotonic()
        waited = subprocess.Popen([str(self.rg), 'zzz'], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                  env={**os.environ, 'RG_GUARD_TIMEOUT': '1'})
        self.assertEqual(waited.wait(15), 124)
        waited.stdin.close()
        self.assertLess(time.monotonic() - started, 5)

    def test_an_old_wrapper_is_updated_and_uninstall_puts_the_binary_back(self):
        memguard.rg_install(self.rg, 4096)
        self.assertEqual(memguard.rg_install(self.rg, 4096)['result'], 'already_wrapped')
        self.assertEqual(memguard.rg_install(self.rg, 2048)['result'], 'updated')
        self.assertEqual(self.held()[0]['Max address space'], str(2048 << 20))
        self.assertEqual(memguard.rg_uninstall(self.rg)['result'], 'restored')
        self.assertEqual(memguard.rg_state(self.rg), 'elf')
        self.assertFalse((self.rg.parent / '.real').exists())


class AlertTests(unittest.TestCase):
    """The Bridge's side: each alert to its task's topic, or to the owner's private chat."""

    def setUp(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        self.state, self.outbox = root / 'harness-cli_x', root / 'guard' / 'outbox'
        self.outbox.mkdir(parents=True)
        config = root / 'memguard.json'
        config.write_text(json.dumps({'owner': memguard.OWNER, 'data_dir': str(self.outbox.parent)}))
        patcher = mock.patch.object(memguard, 'CONFIG', config)
        patcher.start()
        self.addCleanup(patcher.stop)
        upsert_job_record(self.state, 'om_task', message_id='om_task', job_id=42, chat_id='oc_topic_chat',
                          reply_to_message_id='om_root', status='done')
        self.sent, self.log, self.owner = [], [], 'oc_owner'
        def send_message(profile, chat, text, key, reply_to_message_id='', voice=None, on_sent=None):
            self.sent.append((chat, reply_to_message_id, text, key))
            if on_sent:
                on_sent(f'om_sent{len(self.sent)}')
            return True
        messenger = SimpleNamespace(send_message=send_message)
        runtime = SimpleNamespace(log=self.log.append, access=SimpleNamespace(notify_chat=lambda: self.owner))
        voice = SimpleNamespace(safe_key=lambda value: value[:50])
        self.alerts = MemguardAlerts(runtime, messenger, voice)
        self.ctx = SimpleNamespace(profile='harness', state_dir=self.state)
        self.n = 0

    def alert(self, text, task_dir=None, rule='search_rss'):
        self.n += 1
        path = self.outbox / f'20261104T000000{self.n:06d}Z-1-{self.n}.json'
        path.write_text(json.dumps({'id': path.stem, 'rule': rule, 'text': text, 'task_dir': task_dir}))
        return path

    def test_a_tasks_alert_goes_to_its_topic_and_one_without_a_task_to_the_owner(self):
        self.alert('【内存看门狗】已终止失控搜索进程（killed）', str(self.state / 'runs' / 'om_task'))
        self.alert('【内存看门狗】容器匿名内存已达 81%', rule='container')
        other = self.alert('另一个机器人的任务', '/elsewhere/harness-cli_y/runs/om_other')

        self.alerts.send_pending(self.ctx)

        self.assertEqual([(chat, reply, text) for chat, reply, text, _ in self.sent], [
            ('oc_topic_chat', 'om_root', '【内存看门狗】已终止失控搜索进程（killed）\n任务：#42'),
            ('oc_owner', '', '【内存看门狗】容器匿名内存已达 81%')])
        self.assertEqual(sorted(p.name for p in self.outbox.iterdir()), [other.name])  # Left for its Bridge.
        self.assertTrue(all(key.startswith('memguard-20261104T') for *_, key in self.sent))
        # The one at the owner's top level is the Bridge's own message (app/panels/pins.py remember_notice: a reply to it is the
        # butler's); the one in the task's topic is that topic's (2026-11-21 T622).
        self.assertEqual([pins.panel_message(self.state, chat, f'om_sent{n}') for n, (chat, *_) in enumerate(self.sent, 1)],
                         [False, True])

    def test_with_the_nodes_on_the_container_alert_is_left_to_them(self):
        container = self.alert('【内存看门狗】容器匿名内存已达 81%', rule='container')
        self.alert('【内存看门狗】已终止失控搜索进程（killed）')
        with mock.patch.dict(os.environ, {'COVEY_NODE_LISTEN': '[::]:1'}):
            self.alerts.send_pending(self.ctx)
        self.assertEqual([text for _, _, text, _ in self.sent], ['【内存看门狗】已终止失控搜索进程（killed）'])
        self.assertFalse(container.exists())
        self.assertIn('memory watchdog alert dropped (the nodes alert on memory)', self.log)

    def test_an_alert_waits_for_the_owners_chat_and_old_ones_are_dropped(self):
        self.owner = ''
        waiting = self.alert('等主人私聊')
        self.alerts.send_pending(self.ctx)
        self.assertEqual((self.sent, waiting.exists()), ([], True))
        old = time.time() - memguard_alerts.MAX_AGE - 60
        os.utime(waiting, (old, old))
        (self.outbox / 'broken.json').write_text('{')
        self.alerts.send_pending(self.ctx)
        self.assertEqual(list(self.outbox.iterdir()), [])
        self.assertEqual(self.log, ['memory watchdog alert dropped (expired)', 'memory watchdog alert dropped (unreadable)'])

    def test_at_most_six_an_hour_and_the_next_one_says_how_many_were_not_sent(self):
        for n in range(8):
            self.alert(f'告警 {n}')
        self.alerts.send_pending(self.ctx)
        self.assertEqual(len(self.sent), memguard_alerts.PER_HOUR)
        self.assertEqual(self.alerts.suppressed, 2)
        self.alerts.sent = collections.deque()  # An hour later.
        self.alert('告警 8')
        self.alerts.send_pending(self.ctx)
        self.assertEqual(self.sent[-1][2], '告警 8\n另有 2 条告警因限流没有发送，见看门狗数据目录的 alerts.jsonl。')
        self.assertEqual(list(self.outbox.iterdir()), [])


class CopyTests(unittest.TestCase):
    def test_its_copies_of_core_task_processes_stay_the_same(self):
        # memguard.py runs as one file copied to local disk, without the package, so it keeps its own copy of the
        # search tools and the argv redaction of core/task_processes.py; the two must not drift apart.
        import shlex
        from covey.core import task_processes
        self.assertEqual(set(memguard.SEARCH_NAMES), task_processes.SEARCH_TOOLS)
        self.assertEqual(memguard.OWNER_ENVS, task_processes.OWNER_ENVS)
        self.assertIn('bfs', memguard.SEARCH_NAMES)
        self.assertIn('bfs', memguard.GROUP_TARGET_COMMS)
        self.assertIn('bfs', task_processes.SEARCH_TOOLS)
        self.assertEqual(set(memguard.FIND_ACTIONS), task_processes.FIND_ACTIONS)
        for mine, core in ((memguard.SECRET_KV, task_processes.SECRET_VALUE),
                           (memguard.SECRET_FLAG, task_processes.SECRET_FLAG), (memguard.LONG, task_processes.LONG_RUN)):
            self.assertEqual((mine.pattern, mine.flags), (core.pattern, core.flags))
        argv = ['curl', '--token', 'fake-value', 'API_KEY=fake', 'x' * 45, '--password=fake', 'plain']
        self.assertEqual(' '.join(shlex.quote(arg) for arg in memguard.redact_argv(argv)),
                         task_processes.short_command(argv, limit=10_000))


class StatusDaemonScanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)

    def _add_proc(self, proc_root, pid, state, argv):
        pdir = proc_root / str(pid)
        pdir.mkdir(parents=True)
        # Minimal /proc/<pid>/stat with enough fields for parse_stat (index 21 = rss).
        fields = [state, '1', str(pid)] + ['0'] * 20
        (pdir / 'stat').write_text(f'{pid} (python3) ' + ' '.join(fields) + '\n')
        (pdir / 'cmdline').write_bytes(b'\0'.join(a.encode() for a in argv) + b'\0')

    def test_status_detects_multiple_memguard_daemons_from_proc(self):
        import contextlib
        import io
        proc_root = self.root / 'proc'
        self._add_proc(proc_root, 101, 'S', ['python3', '-B', '/absolute/.local/libexec/lark-bridge/memguard.py',
                                             'daemon', '--config', '/absolute/.config/lark-bridge-service/memguard.json'])
        self._add_proc(proc_root, 202, 'S', ['python3', '-B', '/tmp/agy-home-abc/.local/libexec/lark-bridge/memguard.py',
                                             'daemon', '--config=/tmp/agy-home-abc/.config/lark-bridge-service/memguard.json'])
        self._add_proc(proc_root, 303, 'S', ['python3', '-B', '/absolute/.local/libexec/lark-bridge/memguard.py',
                                             'run', '--config', '/absolute/.config/lark-bridge-service/memguard.json',
                                             '--parent-pid', '101'])
        self._add_proc(proc_root, 404, 'Z', ['python3', '-B', '/absolute/.local/libexec/lark-bridge/memguard.py',
                                             'daemon', '--config', '/z/memguard.json'])
        self._add_proc(proc_root, 505, 'S', ['python3', '-B', 'other.py', 'daemon'])

        daemons = memguard.list_daemons(str(proc_root))
        self.assertEqual(daemons, [
            {'pid': 101, 'config': '/absolute/.config/lark-bridge-service/memguard.json'},
            {'pid': 202, 'config': '/tmp/agy-home-abc/.config/lark-bridge-service/memguard.json'},
        ])

        cfg = self.root / 'memguard.json'
        cfg.write_text(json.dumps({'owner': memguard.OWNER, 'enabled': True}))
        buf = io.StringIO()
        with mock.patch.object(memguard, 'query', return_value={'pid': 101}), \
                mock.patch.object(memguard, 'list_daemons', return_value=daemons), \
                mock.patch.object(memguard, 'rg_target', return_value=None), \
                contextlib.redirect_stdout(buf):
            self.assertEqual(memguard.cmd_status(SimpleNamespace(config=str(cfg))), 0)
        report = json.loads(buf.getvalue())
        self.assertTrue(report['running'])
        self.assertEqual(report['extra_daemon_pids'], [202])
        self.assertIn('202', report['warning'])

        buf_ok = io.StringIO()
        with mock.patch.object(memguard, 'query', return_value={'pid': 101}), \
                mock.patch.object(memguard, 'list_daemons', return_value=[daemons[0]]), \
                mock.patch.object(memguard, 'rg_target', return_value=None), \
                contextlib.redirect_stdout(buf_ok):
            self.assertEqual(memguard.cmd_status(SimpleNamespace(config=str(cfg))), 0)
        ok_report = json.loads(buf_ok.getvalue())
        self.assertEqual(ok_report['extra_daemon_pids'], [])
        self.assertNotIn('warning', ok_report)

        buf_orphan = io.StringIO()
        with mock.patch.object(memguard, 'query', return_value=None), \
                mock.patch.object(memguard, 'list_daemons', return_value=[daemons[1]]), \
                mock.patch.object(memguard, 'rg_target', return_value=None), \
                contextlib.redirect_stdout(buf_orphan):
            self.assertEqual(memguard.cmd_status(SimpleNamespace(config=str(cfg))), 0)
        orphan_report = json.loads(buf_orphan.getvalue())
        self.assertFalse(orphan_report['running'])
        self.assertEqual(orphan_report['extra_daemon_pids'], [202])
        self.assertIn('202', orphan_report['warning'])


class SharedDiskWatchdogTests(GuardCase):
    def _make_guard(self, probe_path, **overrides):
        config, data = self.config(
            disk_probe_enabled=True,
            disk_probe_path=str(probe_path),
            disk_probe_interval_seconds=0.5,
            disk_yellow_ms=20.0,
            disk_yellow_hold_seconds=30.0,
            disk_red_ms=50.0,
            disk_red_hold_seconds=10.0,
            disk_recover_ms=5.0,
            disk_recover_hold_seconds=60.0,
            disk_alert_cooldown_seconds=180.0,
            disk_throttle_enabled=True,
            disk_throttle_min_d_procs=8,
            disk_throttle_stop_seconds=0.06,
            disk_throttle_run_seconds=0.04,
            container_alert_ratio=2.0,
            **overrides,
        )
        guard = memguard.Guard(memguard.load_config(config))
        self.addCleanup(guard.shutdown)
        return guard, data

    def _wait_outbox(self, data, rule, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = []
            outbox = data / 'outbox'
            if outbox.is_dir():
                for path in sorted(outbox.glob('*.json')):
                    try:
                        item = json.loads(path.read_text())
                    except (OSError, ValueError):
                        continue
                    if item.get('rule') == rule:
                        found.append(item)
            if found:
                return found
            time.sleep(0.05)
        return []

    def test_bfs_orphan_reaping_and_enable_merges_builtin_defaults(self):
        import contextlib
        import io
        # 1. Default thresholds match the shared-disk watchdog specification.
        self.assertEqual(memguard.DEFAULTS['disk_probe_interval_seconds'], 5.0)
        self.assertEqual(memguard.DEFAULTS['disk_yellow_ms'], 20.0)
        self.assertEqual(memguard.DEFAULTS['disk_yellow_hold_seconds'], 30.0)
        self.assertEqual(memguard.DEFAULTS['disk_red_ms'], 50.0)
        self.assertEqual(memguard.DEFAULTS['disk_recover_ms'], 5.0)
        self.assertEqual(memguard.DEFAULTS['disk_recover_hold_seconds'], 60.0)
        self.assertEqual(memguard.DEFAULTS['disk_throttle_stop_seconds'], 0.8)
        self.assertEqual(memguard.DEFAULTS['disk_throttle_run_seconds'], 0.2)
        self.assertEqual(memguard.DEFAULTS['disk_throttle_min_d_procs'], 8)

        # 2. cmd_enable merges newly added built-ins (bfs, core daemons) into an older memguard.json.
        old_cfg = self.run_dir / 'legacy-memguard.json'
        old_cfg.write_text(json.dumps({
            'owner': memguard.OWNER,
            'enabled': True,
            'data_dir': str(self.run_dir / 'data'),
            'search_names': ['rg', 'find'],
            'group_target_comms': ['git', 'find'],
            'group_protected_cmd_patterns': ['covey_bridge.py', 'custom_watchdog.py'],
        }))
        buf = io.StringIO()
        args = SimpleNamespace(
            data_dir=str(self.run_dir / 'data'), default_data_dir=None, kill=None,
            search_kill_mib=None, group_kill_mib=None, group_protect=None,
            alert_levels_mib=None, rg_guard=None, dry_run=True,
        )
        with mock.patch.object(memguard, 'CONFIG', old_cfg), contextlib.redirect_stdout(buf):
            self.assertEqual(memguard.cmd_enable(args), 0)
        merged = json.loads(buf.getvalue())['config']
        self.assertIn('bfs', merged['search_names'])
        self.assertIn('bfs', merged['group_target_comms'])
        self.assertIn('covey_state.py', merged['group_protected_cmd_patterns'])
        self.assertIn('custom_watchdog.py', merged['group_protected_cmd_patterns'])

        # 3. Orphaned bfs adopted by PID 1 with no pipe reader is killed.
        bfs_bin = Path(self.bin.name) / 'mgt-bfs'
        bfs_bin.symlink_to(sys.executable)
        config, data = self.config(
            search_names=['mgt-bfs'],
            only_comms=['mgt-bfs'],
            container_alert_ratio=2.0,
        )
        orphan = self.spawn('pipe', str(bfs_bin), SLEEP)
        time.sleep(0.5)
        self.assertEqual(memguard.proc_stat(orphan['pid'])['ppid'], 1)
        beat = self.run_worker(config, 4)
        self.assertEqual(beat['errors'], 0, beat.get('last_error'))
        self.assertFalse(alive(orphan['pid']))
        self.assertTrue(any(e['rule'] == 'orphan' and e['pid'] == orphan['pid'] for e in read_jsonl(data / 'events.jsonl')))

    def test_yellow_alert_attributes_culprit_and_never_throttles(self):
        probe_file = self.run_dir / 'probe.dat'
        probe_file.write_bytes(b'ok\n')
        real_ms = memguard.probe_shared_disk_once(probe_file)
        self.assertIsNotNone(real_ms)
        self.assertGreaterEqual(real_ms, 0.0)

        # Spawn a real process in its own session carrying COVEY_OWNER_* markers.
        state = self.run_dir / 'state'
        tdir = state / 'runs' / 'om_scan1'
        tdir.mkdir(parents=True)
        env = {
            **os.environ,
            memguard.TASK_DIR_ENV: str(tdir),
            memguard.OWNER_TOPIC_ENV: 'T3237',
            memguard.OWNER_BG_ENV: 'bg-e9eae8',
            memguard.OWNER_JOB_ENV: '#23237',
        }
        proc = subprocess.Popen(
            [self.prog('mgt-bigpy'), '-c', SLEEP],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=env,
        )
        self.children.append(proc)
        time.sleep(0.2)
        st = memguard.proc_stat(proc.pid)
        self.assertIsNotNone(st)
        d_proc = {**st, 'state': 'D', 'age': 5.0}

        # Also test fallback attribution via handoff.json + topic.json + bg.json when COVEY_OWNER_* are absent.
        tdir_fb = state / 'runs' / 'om_fallback'
        (tdir_fb / 'bg' / 'bg-abc123').mkdir(parents=True)
        (state / 'topics' / 'tid-99').mkdir(parents=True)
        (tdir_fb / 'handoff.json').write_text(json.dumps({'job': {'fields': {'job_id': 9001, 'topic_id': 'tid-99'}}}))
        (state / 'topics' / 'tid-99' / 'topic.json').write_text(json.dumps({'topic_id': 'tid-99', 'topic_number': 4001}))
        proc_fb = subprocess.Popen(
            [self.prog('mgt-bigpy'), '-c', SLEEP],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            env={'PATH': os.environ.get('PATH', ''), memguard.TASK_DIR_ENV: str(tdir_fb)},
        )
        self.children.append(proc_fb)
        time.sleep(0.2)
        st_fb = memguard.proc_stat(proc_fb.pid)
        (tdir_fb / 'bg' / 'bg-abc123' / 'bg.json').write_text(json.dumps({'id': 'bg-abc123', 'pgid': st_fb['pgrp'], 'pid': proc_fb.pid}))

        guard, data = self._make_guard(probe_file, only_comms=['mgt-bigpy'])
        fb_attr = guard.attribute_pgrp(st_fb['pgrp'], [st_fb])
        self.assertEqual(fb_attr['label'], 'T4001 / bg-abc123 / job-#9001')

        orig_read_text = memguard.read_text

        def fake_read_text(path, limit=65536):
            if path == f'/proc/{proc.pid}/wchan':
                return 'lookup_slow'
            return orig_read_text(path, limit)

        with mock.patch.object(guard.disk_probe, 'poll', return_value=(25.0, False)), \
                mock.patch.object(memguard, 'read_text', side_effect=fake_read_text):
            guard.check_shared_disk([d_proc], now=100.0)
            guard.check_shared_disk([d_proc], now=120.0)  # 20 s < 30 s: no alert yet.
            self.assertEqual(self._wait_outbox(data, 'disk_slow', timeout=0.2), [])
            guard.check_shared_disk([d_proc], now=131.0)  # 31 s >= 30 s: yellow alert fires.

        alerts = self._wait_outbox(data, 'disk_slow')
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['task_dir'], str(tdir))
        self.assertIn('黄灯', alerts[0]['text'])
        self.assertIn('T3237 / bg-e9eae8 / job-#23237', alerts[0]['text'])
        self.assertIn('lookup_slow', alerts[0]['text'])
        self.assertEqual(guard.throttler.active_pgrps(), {})

    def test_red_light_auto_pulse_throttles_and_auto_recovers_after_60s_below_5ms(self):
        probe_file = self.run_dir / 'probe-red.dat'
        probe_file.write_bytes(b'ok\n')
        tick_file = self.run_dir / 'counter.txt'
        loop_code = (
            'import pathlib, time; p = pathlib.Path(' + repr(str(tick_file)) + '); n = 0\n'
            'while True:\n'
            '    n += 1; p.write_text(str(n)); time.sleep(0.02)\n'
        )
        tdir = self.run_dir / 'state' / 'runs' / 'om_red'
        tdir.mkdir(parents=True)
        env = {
            **os.environ,
            memguard.TASK_DIR_ENV: str(tdir),
            memguard.OWNER_TOPIC_ENV: 'T3237',
            memguard.OWNER_BG_ENV: 'bg-e9eae8',
            memguard.OWNER_JOB_ENV: '#23237',
        }
        proc = subprocess.Popen(
            [self.prog('mgt-bigpy'), '-c', loop_code],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=env,
        )
        self.children.append(proc)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not tick_file.exists():
            time.sleep(0.02)
        st = memguard.proc_stat(proc.pid)
        self.assertIsNotNone(st)
        d_proc = {**st, 'state': 'D', 'age': 5.0}

        guard, data = self._make_guard(probe_file, only_comms=['mgt-bigpy'])
        orig_read_text = memguard.read_text

        def fake_read_text(path, limit=65536):
            if path == f'/proc/{proc.pid}/wchan':
                return 'nfs_lookup'
            return orig_read_text(path, limit)

        # 1. Sustained red (>50 ms for >= 10 s) engages pulse throttling without killing the process.
        with mock.patch.object(guard.disk_probe, 'poll', return_value=(68.0, False)), \
                mock.patch.object(memguard, 'read_text', side_effect=fake_read_text):
            guard.check_shared_disk([d_proc], now=200.0)  # Starts red hold window.
            self.assertEqual(guard.throttler.active_pgrps(), {})
            guard.check_shared_disk([d_proc], now=211.0)  # >= 10 s: red fires and engages pulse throttle!

        self.assertIn(st['pgrp'], guard.throttler.active_pgrps())
        red_alerts = self._wait_outbox(data, 'disk_throttle')
        self.assertEqual(len(red_alerts), 1)
        self.assertIn('红灯', red_alerts[0]['text'])
        self.assertIn('T3237 / bg-e9eae8 / job-#23237', red_alerts[0]['text'])
        self.assertIn('SIGSTOP', red_alerts[0]['text'])

        # Wait for at least one pulse cycle; verify progress is preserved and process stays alive.
        before_pulse = int(tick_file.read_text() or '0')
        time.sleep(0.28)
        active = guard.throttler.active_pgrps()
        self.assertIn(st['pgrp'], active)
        self.assertGreaterEqual(active[st['pgrp']]['pulses'], 1)
        self.assertIsNone(proc.poll())
        self.assertGreater(int(tick_file.read_text() or '0'), before_pulse)

        # 2. Recovery requires < 5 ms for an unbroken 60 s window; any spike resets the timer.
        with mock.patch.object(guard.disk_probe, 'poll', return_value=(3.0, False)):
            guard.check_shared_disk([d_proc], now=220.0)
            guard.check_shared_disk([d_proc], now=260.0)  # 40 s < 60 s -> still throttled.
        self.assertIn(st['pgrp'], guard.throttler.active_pgrps())

        with mock.patch.object(guard.disk_probe, 'poll', return_value=(12.0, False)):
            guard.check_shared_disk([d_proc], now=270.0)  # Spike >= 5 ms resets recovery countdown.
        self.assertIn(st['pgrp'], guard.throttler.active_pgrps())

        with mock.patch.object(guard.disk_probe, 'poll', return_value=(2.0, False)):
            guard.check_shared_disk([d_proc], now=275.0)  # Restart countdown at 275.
            guard.check_shared_disk([d_proc], now=325.0)  # 50 s < 60 s -> still throttled.
            self.assertIn(st['pgrp'], guard.throttler.active_pgrps())
            guard.check_shared_disk([d_proc], now=336.0)  # 61 s >= 60 s -> auto-released!

        self.assertEqual(guard.throttler.active_pgrps(), {})
        rec_alerts = self._wait_outbox(data, 'disk_recovered')
        self.assertEqual(len(rec_alerts), 1)
        self.assertIn('自动解除脉冲限速', rec_alerts[0]['text'])
        self.assertIn('T3237 / bg-e9eae8 / job-#23237', rec_alerts[0]['text'])

        # Process resumes full speed and is not left stopped in 'T' state.
        after_release = int(tick_file.read_text() or '0')
        time.sleep(0.15)
        self.assertGreater(int(tick_file.read_text() or '0'), after_release)
        self.assertNotEqual((memguard.proc_stat(proc.pid) or {}).get('state'), 'T')

    def test_whitelist_protects_core_daemons_and_8_d_state_swarm_qualifies_and_shutdown_resumes(self):
        probe_file = self.run_dir / 'probe-wl.dat'
        probe_file.write_bytes(b'ok\n')
        guard, _ = self._make_guard(
            probe_file,
            only_comms=['mgt-bigpy', 'python3', 'systemd', 'bash'],
            group_protected_cmd_patterns=[*memguard.GROUP_PROTECTED_CMD_PATTERNS, 'custom_daemon.py'],
        )

        # 1. Core daemons & whitelisted cmdline patterns are ALWAYS protected even with >= 8 D-state or COVEY_OWNER_BG.
        protected_cases = [
            ('bridge', 'python3', ['python3', 'bin/covey_bridge.py'], True),
            ('state', 'python3', ['python3', 'bin/covey_state.py'], True),
            ('manager', 'python3', ['python3', 'bin/covey_service.py'], True),
            ('memguard', 'python3', ['python3', 'memguard.py', 'run'], True),
            ('custom', 'python3', ['python3', 'custom_daemon.py'], True),
            ('systemd', 'systemd', ['systemd'], False),
            ('plain_shell', 'bash', ['bash', '-l'], False),
        ]
        for idx, (label, comm, argv, has_bg) in enumerate(protected_cases, start=1):
            pgrp = 90000 + idx
            members = [{'pid': pgrp + j, 'comm': comm, 'state': 'D', 'ppid': 1, 'pgrp': pgrp,
                        'starttime': 100 + j, 'rss': 1024, 'age': 10.0} for j in range(10 if label != 'plain_shell' else 1)]
            with mock.patch.object(guard, 'cmdline', return_value=argv):
                self.assertTrue(guard.is_pgrp_protected(pgrp, members, has_owner_bg=has_bg), label)

        # Interactive bash inside a COVEY_OWNER_BG command (no daemon inside) IS allowed to be throttled.
        bg_shell = [{'pid': 91000, 'comm': 'bash', 'state': 'S', 'ppid': 1, 'pgrp': 91000, 'starttime': 1, 'rss': 1024, 'age': 5.0}]
        with mock.patch.object(guard, 'cmdline', return_value=['bash', '-c', 'python3 scan.py']):
            self.assertFalse(guard.is_pgrp_protected(91000, bg_shell, has_owner_bg=True))

        # 2. A non-protected swarm with >= 8 D-state workers qualifies even without COVEY_OWNER_BG; protected pgrp does not.
        swarm_pgrp = 92000
        protected_pgrp = 93000
        swarm_procs = [{'pid': swarm_pgrp + i, 'comm': 'mgt-bigpy', 'state': 'D', 'ppid': 1, 'pgrp': swarm_pgrp,
                        'starttime': 200 + i, 'rss': 1024, 'age': 10.0} for i in range(8)]
        prot_procs = [{'pid': protected_pgrp + i, 'comm': 'python3', 'state': 'D', 'ppid': 1, 'pgrp': protected_pgrp,
                       'starttime': 300 + i, 'rss': 1024, 'age': 10.0} for i in range(8)]

        def fake_cmd(pid):
            if pid >= protected_pgrp:
                return ['python3', 'bin/covey_state.py']
            return ['python3', 'scan_overlap.py', '--workers', '8']

        empty_marks = {'task_dir': None, 'topic': None, 'bg': None, 'job': None, 'topic_id': None}
        with mock.patch.object(guard, 'cmdline', side_effect=fake_cmd), \
                mock.patch.object(guard, 'env_markers', return_value=empty_marks), \
                mock.patch.object(guard, '_sample_proc_io_rates', return_value={}), \
                mock.patch.object(memguard, 'read_text', return_value='path_openat'):
            culprits = {c['pgrp']: c for c in guard.analyze_disk_culprits(swarm_procs + prot_procs, now=100.0)}
        self.assertTrue(culprits[swarm_pgrp]['throttle_eligible'])
        self.assertFalse(culprits[swarm_pgrp]['protected'])
        self.assertTrue(culprits[protected_pgrp]['protected'])
        self.assertFalse(culprits[protected_pgrp]['throttle_eligible'])

        # 3. Worker shutdown immediately sends SIGCONT and never leaves a throttled child frozen in 'T'.
        child = subprocess.Popen(
            [self.prog('mgt-bigpy'), '-c', SLEEP],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        self.children.append(child)
        time.sleep(0.15)
        cst = memguard.proc_stat(child.pid)
        guard.throttler.engage(cst['pgrp'], {(cst['pid'], cst['starttime'])}, 'T999 / bg-test', has_owner_bg=True)
        time.sleep(0.12)
        guard.shutdown()
        time.sleep(0.05)
        self.assertEqual(guard.throttler.active_pgrps(), {})
        self.assertNotEqual((memguard.proc_stat(child.pid) or {}).get('state'), 'T')


if __name__ == '__main__':
    unittest.main()
