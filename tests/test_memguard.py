"""The memory watchdog (service/memguard.py) and the Bridge's sending of its alerts (app/panels/memguard_alerts.py).

Only processes named mgt-* are in the rules' scope (only_comms), so the low test thresholds never touch real
work; the rg wrapper is exercised on a copy of an rg binary, never on the installed one.
"""
from __future__ import annotations

import collections
import contextlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from support import exec_tempdir
from support.memguard import GuardCase, alive
from support.processes import leftover_check

from covey.app.panels import memguard_alerts, pins
from covey.app.panels.memguard_alerts import MemguardAlerts
from covey.core import bg, bg_cli
from covey.core.jobs import upsert_job_record
from covey.service import memguard

setUpModule, tearDownModule = leftover_check(timeout=5)
HOLD = ('import sys, time; n = int(sys.argv[1]) << 20; a = bytearray(n); '
        'a[::4096] = b"x" * len(range(0, n, 4096)); time.sleep(float(sys.argv[2]))')
SLEEP = 'import time; time.sleep(60)'
# What ``covey bg`` ran a command under before the wrapper outlived a SIGSTOP (no ``set +m``, one ``wait``, and no
# COVEY_OWNER_BG in the command's environment): tasks started then still run after an upgrade.
OLD_BG_WRAPPER = (
    'exec 3>&1 >/dev/null 2>&1\n'
    'set -m\n'
    'dir=$1\n'
    'shift\n'
    '"$@" 1>&3 2>&3 3>&- &\n'
    'child=$!\n'
    'exec 3>&-\n'
    'printf \'%s\\n\' "$child" > "$dir/.pgid.tmp.$$" && mv -f "$dir/.pgid.tmp.$$" "$dir/pgid"\n'
    'wait "$child"\n'
    'rc=$?\n'
    'now=$(date +%s || echo 0)\n'
    'printf \'{"rc":%d,"ended_at":%s}\\n\' "$rc" "$now" > "$dir/.exit.tmp.$$" '
    '&& mv -f "$dir/.exit.tmp.$$" "$dir/exit.json"\n'
    'exit 0\n'
)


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

    def _wait_outbox(self, data, rule, timeout=15.0):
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
        self.assertIn('covey_browser_mcp.py', merged['group_protected_cmd_patterns'])
        self.assertIn('covey_butler_mcp.py', merged['group_protected_cmd_patterns'])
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
            'import time; f = open(' + repr(str(tick_file)) + ', "a", encoding="utf-8")\n'
            'end = time.monotonic() + 60\n'
            'while time.monotonic() < end:\n'
            '    f.write("1\\n"); f.flush(); time.sleep(0.02)\n'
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
        before_pulse = len(tick_file.read_text().splitlines())
        time.sleep(0.28)
        active = guard.throttler.active_pgrps()
        self.assertIn(st['pgrp'], active)
        self.assertGreaterEqual(active[st['pgrp']]['pulses'], 1)
        self.assertIsNone(proc.poll())
        self.assertGreater(len(tick_file.read_text().splitlines()), before_pulse)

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
        after_release = len(tick_file.read_text().splitlines())
        time.sleep(0.15)
        self.assertGreater(len(tick_file.read_text().splitlines()), after_release)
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
            ('browser', 'python3', ['python3', 'bin/covey_browser.py', 'serve'], True),
            ('browser_mcp', 'python3',
             ['/usr/local/bin/python3', '-B', '/opt/covey/bin/covey_browser_mcp.py', '--home', '/data/web-browser', '--topic', 'abc'],
             True),
            ('butler_mcp', 'python3', ['/usr/local/bin/python3', '-B', '/opt/covey/bin/covey_butler_mcp.py'], True),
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

    def test_disk_probe_default_uncreated_path_auto_creates_and_enable_creates_probe(self):
        import contextlib
        import io
        # 1. Legacy config without disk_probe_path falls back to data_dir/.disk-probe (not pre-created).
        legacy_data = self.run_dir / 'legacy-nfs-guard'
        legacy_data.mkdir(parents=True)
        expected_fallback = legacy_data / '.disk-probe'
        self.assertFalse(expected_fallback.exists())
        cfg = json.loads(json.dumps(memguard.DEFAULTS))
        cfg.update(
            data_dir=str(legacy_data),
            data_mount=[str(legacy_data), 'nfs4'],
            disk_probe_enabled=True,
            disk_probe_path=None,
            disk_probe_interval_seconds=0.5,
            disk_yellow_ms=20.0,
            disk_yellow_hold_seconds=30.0,
            disk_red_ms=50.0,
            disk_red_hold_seconds=10.0,
            only_comms=['mgt-bigpy'],
        )
        guard = memguard.Guard(cfg)
        self.addCleanup(guard.shutdown)
        self.assertEqual(guard.disk_probe.path, expected_fallback)
        latency_ms, _ = guard.disk_probe.poll(now=100.0)
        self.assertIsNotNone(latency_ms)
        self.assertGreaterEqual(latency_ms, 0.0)
        self.assertTrue(expected_fallback.is_file())
        guard.check_shared_disk([], now=101.0)
        self.assertIsNotNone(guard.disk_last_ms)

        # Missing parent directory must NOT be fabricated (e.g. unmounted NAS path).
        missing_parent_probe = self.run_dir / 'does-not-exist-mount' / '.disk-probe'
        self.assertIsNone(memguard.probe_shared_disk_once(missing_parent_probe))
        self.assertFalse(missing_parent_probe.parent.exists())

        # 2. Real cmd_enable (dry_run=False) on network storage writes disk_probe_path AND creates the file immediately.
        nfs_root = self.run_dir / 'fake-nfs'
        legacy_dir = nfs_root / 'bridge-services' / 'memory-guard'
        legacy_dir.mkdir(parents=True)
        local_dir = self.run_dir / 'local-memguard'
        cfg_file = self.run_dir / 'etc' / 'memguard.json'
        inst_file = self.run_dir / 'etc' / 'memguard.py'
        args = SimpleNamespace(
            data_dir=None, default_data_dir=str(local_dir), kill=None,
            search_kill_mib=None, group_kill_mib=None, group_protect=None,
            alert_levels_mib=None, rg_guard=None, dry_run=False,
        )
        buf = io.StringIO()
        with mock.patch.object(memguard, 'CONFIG', cfg_file), \
                mock.patch.object(memguard, 'INSTALLED', inst_file), \
                mock.patch.object(memguard, '_resolve_default_data_dirs', return_value=(legacy_dir, local_dir, True)), \
                mock.patch.object(memguard, 'stop_daemon', return_value=None), \
                mock.patch.object(memguard, 'start_daemon', return_value={'pid': 0}), \
                contextlib.redirect_stdout(buf):
            self.assertEqual(memguard.cmd_enable(args), 0)
        written = json.loads(cfg_file.read_text(encoding='utf-8'))
        probe_path = Path(written['disk_probe_path'])
        self.assertEqual(probe_path, nfs_root / 'bridge-services' / '.disk-probe')
        self.assertTrue(probe_path.is_file())
        self.assertIsNotNone(memguard.probe_shared_disk_once(probe_path))

        # Construct a Guard from the enabled config and confirm poll() reads real latency without pre-seeding.
        probe_path.unlink()  # Also verify Guard self-heals if the probe file is later removed.
        guard2 = memguard.Guard(written)
        self.addCleanup(guard2.shutdown)
        ms2, _ = guard2.disk_probe.poll(now=100.0)
        self.assertIsNotNone(ms2)
        self.assertTrue(probe_path.is_file())

    def test_owner_bg_requires_real_pressure_and_attribution_respects_time_budget(self):
        probe_file = self.run_dir / 'probe-p2.dat'
        probe_file.write_bytes(b'ok\n')
        guard, _ = self._make_guard(
            probe_file,
            only_comms=['mgt-bigpy', 'rg'],
            disk_high_io_ops_per_s=500.0,
            disk_attribution_budget_seconds=0.05,
        )
        mount_root = str(self.run_dir)
        guard.disk_probe_mount = (mount_root, 'nfs4')

        # 4 COVEY_OWNER_BG groups whose cwd sits on the shared mount:
        # 80001: normal idle test job (d=0, io=0, search=0) -> must NOT be throttled!
        # 80002: bg job with rg but zero pressure (d=0, io=0) -> must NOT be throttled!
        # 80003: bg job with high I/O (d=0, io=800 ops/s) -> MUST be throttle-eligible!
        # 80004: bg job with D-state worker (d=1, io=0) -> MUST be throttle-eligible!
        procs = [
            {'pid': 80001, 'comm': 'mgt-bigpy', 'state': 'S', 'ppid': 1, 'pgrp': 80001, 'starttime': 1, 'rss': 1024, 'age': 5.0},
            {'pid': 80002, 'comm': 'rg', 'state': 'S', 'ppid': 1, 'pgrp': 80002, 'starttime': 2, 'rss': 1024, 'age': 5.0},
            {'pid': 80003, 'comm': 'mgt-bigpy', 'state': 'R', 'ppid': 1, 'pgrp': 80003, 'starttime': 3, 'rss': 1024, 'age': 5.0},
            {'pid': 80004, 'comm': 'mgt-bigpy', 'state': 'D', 'ppid': 1, 'pgrp': 80004, 'starttime': 4, 'rss': 1024, 'age': 5.0},
        ]

        def fake_marks(pid):
            return {'task_dir': None, 'topic': 'T108', 'bg': f'bg-{pid}', 'job': '#1', 'topic_id': None}

        with mock.patch.object(guard, '_sample_proc_io_rates', return_value={80003: 800.0}), \
                mock.patch.object(guard, 'env_markers', side_effect=fake_marks), \
                mock.patch.object(guard, 'cmdline', return_value=['python3', 'worker.py']), \
                mock.patch.object(memguard, 'readlink', return_value=mount_root + '/work'), \
                mock.patch.object(memguard, 'read_text', return_value='nfs_lookup'):
            by_pg = {c['pgrp']: c for c in guard.analyze_disk_culprits(procs, now=100.0)}

        self.assertFalse((by_pg.get(80001) or {}).get('throttle_eligible', False))
        self.assertFalse((by_pg.get(80002) or {}).get('throttle_eligible', False))
        self.assertIn(80003, by_pg)
        self.assertTrue(by_pg[80003]['throttle_eligible'])
        self.assertIn(80004, by_pg)
        self.assertTrue(by_pg[80004]['throttle_eligible'])

        # Time budget: 5 D-state groups where each attribution call takes 35 ms under a 50 ms budget must truncate early,
        # while still preserving fallback pgid label and >=8 D-state throttling eligibility.
        swarm_procs = []
        for idx in range(5):
            pg = 81000 + idx * 20
            for j in range(8):
                swarm_procs.append({
                    'pid': pg + j, 'comm': 'mgt-bigpy', 'state': 'D', 'ppid': 1, 'pgrp': pg,
                    'starttime': 10 + j, 'rss': 1024, 'age': 5.0,
                })

        attr_calls = []

        def slow_attr(pgrp, members, deadline=None, **_):
            attr_calls.append(pgrp)
            time.sleep(0.035)
            return {'task_dir': None, 'topic': 'T108', 'bg': None, 'job': None, 'topic_id': None, 'label': f'T108 ({pgrp})'}

        with mock.patch.object(guard, '_sample_proc_io_rates', return_value={}), \
                mock.patch.object(guard, 'attribute_pgrp', side_effect=slow_attr), \
                mock.patch.object(guard, 'cmdline', return_value=['python3', 'scan.py']), \
                mock.patch.object(memguard, 'readlink', return_value=mount_root + '/work'), \
                mock.patch.object(memguard, 'read_text', return_value='lookup_slow'):
            culprits = guard.analyze_disk_culprits(swarm_procs, now=100.0)

        self.assertEqual(len(culprits), 5)
        self.assertLess(len(attr_calls), 5, f'expected attribution time budget to stop early, got {len(attr_calls)} calls')
        self.assertGreaterEqual(len(attr_calls), 1)
        # Even groups skipped after the budget expired remain throttle-eligible via >=8 D-state and carry fallback pgid label.
        fallback_items = [c for c in culprits if c['pgrp'] not in attr_calls]
        self.assertTrue(fallback_items)
        for item in fallback_items:
            self.assertEqual(item['attribution']['label'], f"pgid={item['pgrp']}")
            self.assertTrue(item['throttle_eligible'])

    def _background(self, script, bg_id, marks):
        """A command running under the ``covey bg`` wrapper ``script`` -> (the wrapper, the command's stat as one stuck
        on the disk, the task's directory)."""
        bg_dir = self.run_dir / 'state' / 'runs' / 'om_bg' / 'bg' / bg_id
        bg_dir.mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if k not in (*memguard.TASK_DIR_ENVS, *memguard.OWNER_ENVS)}
        wrapper = subprocess.Popen(
            [bg_cli.BASH_PATH, '-c', script, 'covey-bg', str(bg_dir), self.prog('mgt-bigpy'), '-c', SLEEP],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            env={**env, memguard.TASK_DIR_ENV: str(bg_dir.parents[1]), **marks},
        )
        self.children.append(wrapper)
        deadline = time.monotonic() + 10
        while not (bg_dir / 'pgid').exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        pgid = int((bg_dir / 'pgid').read_text())
        self.pids.append(pgid)
        (bg_dir / 'bg.json').write_text(json.dumps({'id': bg_id, 'pgid': pgid, 'pid': wrapper.pid}))
        while (st := memguard.proc_stat(pgid))['comm'] != 'mgt-bigpy' and time.monotonic() < deadline:
            time.sleep(0.02)  # Forked, not yet the command.
        return wrapper, {**st, 'state': 'D', 'age': 5.0}, bg_dir

    @staticmethod
    def _swarm(st, count=8):
        """``st`` and more members of its group, ``count`` stuck on the disk in all (pids past the kernel's largest)."""
        return [st] + [{**st, 'pid': (1 << 23) + st['pid'] * 8 + n, 'ppid': st['pid']} for n in range(1, count)]

    def test_red_light_pulses_a_new_background_task_and_only_names_one_under_the_old_wrapper(self):
        probe_file = self.run_dir / 'probe-bg.dat'
        probe_file.write_bytes(b'ok\n')
        new, new_st, new_dir = self._background(bg_cli.WRAPPER_SCRIPT, 'bg-new001', {memguard.OWNER_BG_ENV: 'bg-new001'})
        old, old_st, old_dir = self._background(OLD_BG_WRAPPER, 'bg-old001', {})
        guard, data = self._make_guard(probe_file, only_comms=['mgt-bigpy'])
        with mock.patch.object(guard.disk_probe, 'poll', return_value=(68.0, False)):
            for now in (100.0, 111.0):  # The old one with 8 stuck processes: what is stopped whoever it belongs to.
                guard.check_shared_disk([new_st, *self._swarm(old_st)], now=now)
        self.assertEqual(set(guard.throttler.active_pgrps()), {new_st['pgrp']})
        deadline = time.monotonic() + 5
        while guard.throttler.active_pgrps()[new_st['pgrp']]['pulses'] < 3 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertGreaterEqual(guard.throttler.active_pgrps()[new_st['pgrp']]['pulses'], 3)
        for wrapper, bg_dir in ((new, new_dir), (old, old_dir)):
            self.assertIsNone(wrapper.poll(), bg_dir.name)
            self.assertFalse((bg_dir / 'exit.json').exists(), bg_dir.name)
        text = self._wait_outbox(data, 'disk_throttle')[0]['text']
        self.assertRegex(text, r'【已限速】[^\n]*bg-new001')
        self.assertRegex(text, r'【升级前起的长命令，只告警不限速】[^\n]*bg-old001')

        # What it is spared: stopped once, the old wrapper takes its command for ended. The new one waits on.
        guard.throttler.release_all()
        for pgrp in (new_st['pgrp'], old_st['pgrp']):
            os.killpg(pgrp, signal.SIGSTOP)
        self.assertEqual(old.wait(10), 0)
        self.assertEqual(json.loads((old_dir / 'exit.json').read_text())['rc'], 128 + signal.SIGSTOP)
        os.killpg(new_st['pgrp'], signal.SIGCONT)
        self.assertIsNone(new.poll())
        self.assertFalse((new_dir / 'exit.json').exists())

    def test_an_old_background_task_is_told_when_the_shared_disk_answers_nothing(self):
        probe_file = self.run_dir / 'probe-bg2.dat'
        probe_file.write_bytes(b'ok\n')
        _, new_st, _ = self._background(bg_cli.WRAPPER_SCRIPT, 'bg-new002', {memguard.OWNER_BG_ENV: 'bg-new002'})
        _, old_st, old_dir = self._background(OLD_BG_WRAPPER, 'bg-old002', {})
        guard, _ = self._make_guard(probe_file, only_comms=['mgt-bigpy', 'mgt-rg'])
        fake = {**old_st, 'pid': 1 << 23, 'pgrp': 1 << 23, 'ppid': 1}  # Of no wrapper: the swarm any group may be.

        def judged(*groups):
            found = {c['pgrp']: c for c in guard.analyze_disk_culprits([st for group in groups for st in group], now=100.0)}
            return [(found[g[0]['pgrp']]['throttle_eligible'], found[g[0]['pgrp']]['bg_hold'],
                     found[g[0]['pgrp']]['attribution']['bg']) for g in groups]

        # No time left to read any task's files or marks: /proc alone tells the two wrappers apart, and names them.
        guard.disk_attribution_budget = -1.0
        self.assertEqual(judged(self._swarm(old_st), [new_st], self._swarm(fake)),
                         [(False, 'legacy', 'bg-old002'), (True, '', 'bg-new002'), (True, '', None)])
        guard.disk_attribution_budget = 5.0
        # A search tool deeper in the old task, in a group of its own.
        search = {**fake, 'comm': 'mgt-rg', 'ppid': old_st['pid']}
        self.assertEqual(judged([search]), [(False, 'legacy', 'bg-old002')])
        # The wrapper is out of sight: COVEY_OWNER_BG is a new one's.
        with mock.patch.object(guard, 'bg_wrapper', return_value=('', '')):
            self.assertEqual(judged([new_st]), [(True, '', 'bg-new002')])
        # A shell above it that cannot be read may be an old wrapper.
        with mock.patch.object(guard.wrapper_reader, 'read', return_value=None):
            self.assertEqual(judged(self._swarm(old_st))[0][:2], (False, 'unreadable'))
        self.assertFalse((old_dir / 'exit.json').exists())

    def _runaway(self, **marks):
        """A process of no 长命令, in a session of its own with ``marks`` in its environment -> its stat as one stuck on the
        disk. An orphan by that stat: what this run of the tests was started from is not looked at."""
        env = {k: v for k, v in os.environ.items() if k not in (*memguard.TASK_DIR_ENVS, *memguard.OWNER_ENVS)}
        proc = subprocess.Popen([self.prog('mgt-bigpy'), '-c', SLEEP], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True, env={**env, **marks})
        self.children.append(proc)
        return {**memguard.proc_stat(proc.pid), 'comm': 'mgt-bigpy', 'ppid': 1, 'state': 'D', 'age': 5.0}

    @contextlib.contextmanager
    def _touches(self, folder):
        """The accesses to paths under ``folder`` while the block runs, by any thread: (what, path, on this thread)."""
        seen, here, under = [], threading.get_ident(), str(folder)

        def spied(name, call):
            def spy(path='.', *args, **kwargs):
                if os.fspath(path).startswith(under):
                    seen.append((name, os.fspath(path), threading.get_ident() == here))
                return call(path, *args, **kwargs)
            return spy

        with contextlib.ExitStack() as stack:
            for owner, name in ((os, 'scandir'), (os, 'listdir'), (os, 'stat'), (memguard, 'read_bytes'),
                                (memguard, 'read_text'), (Path, 'is_dir'), (Path, 'exists')):
                stack.enter_context(mock.patch.object(owner, name, spied(name, getattr(owner, name))))
            yield seen

    def test_a_red_light_judges_every_group_without_touching_the_shared_disk(self):
        probe_file = self.run_dir / 'probe-red-proc.dat'
        probe_file.write_bytes(b'ok\n')
        shared = self.run_dir / 'state'
        new, new_st, new_dir = self._background(bg_cli.WRAPPER_SCRIPT, 'bg-new003', {memguard.OWNER_BG_ENV: 'bg-new003'})
        old, old_st, old_dir = self._background(OLD_BG_WRAPPER, 'bg-old003', {})
        stray = self._runaway(**{memguard.TASK_DIR_ENV: str(new_dir.parents[1])})  # Of the same task, under no wrapper.
        guard, data = self._make_guard(probe_file, only_comms=['mgt-bigpy'])
        self.assertEqual(guard.disk_attribution_budget, 1.5)  # What runs in production: time enough to go and read them.
        procs = [new_st, *self._swarm(old_st), *self._swarm(stray)]
        with mock.patch.object(guard.disk_probe, 'poll', return_value=(68.0, False)), self._touches(shared) as touched:
            guard.check_shared_disk(procs, now=100.0)
            guard.check_shared_disk(procs, now=111.0)
        self.assertEqual(touched, [])
        self.assertEqual(set(guard.throttler.active_pgrps()), {new_st['pgrp'], stray['pgrp']})
        alert = self._wait_outbox(data, 'disk_throttle')[0]
        self.assertRegex(alert['text'], r'【已限速】[^\n]*bg-new003')
        self.assertRegex(alert['text'], rf'【已限速】[^\n]*pgid={stray["pgrp"]}')
        self.assertRegex(alert['text'], r'【升级前起的长命令，只告警不限速】[^\n]*bg-old003')
        self.assertEqual(alert['task_dir'], str(new_dir.parents[1]))
        for wrapper, bg_dir in ((new, new_dir), (old, old_dir)):
            self.assertIsNone(wrapper.poll(), bg_dir.name)
            self.assertFalse((bg_dir / 'exit.json').exists(), bg_dir.name)

        # Short of a red light the files are read, off this thread: a disk that hangs then holds it no longer than its wait.
        with self._touches(shared) as touched:
            guard.analyze_disk_culprits([stray], now=112.0, level='yellow')
        self.assertIn(('scandir', str(new_dir.parent), False), touched)
        self.assertEqual([touch for touch in touched if touch[2]], [])
        held = threading.Event()
        self.addCleanup(held.set)
        for _ in range(guard.file_reader.max_inflight):
            self.assertIsNone(guard.file_reader.call(held.wait, 0.01))
        self.assertEqual(guard.cmdline(stray['pid'])[0], self.prog('mgt-bigpy'))  # /proc is read all the same.

    def test_a_process_covey_bg_watch_looks_on_is_throttled_as_any_other(self):
        probe_file = self.run_dir / 'probe-watch.dat'
        probe_file.write_bytes(b'ok\n')
        bg_dir = self.run_dir / 'state' / 'runs' / 'om_watch' / 'bg' / 'bg-watch1'
        bg_dir.mkdir(parents=True)
        watched = self._runaway(**{memguard.TASK_DIR_ENV: str(bg_dir.parents[1])})
        (bg_dir / 'bg.json').write_text(json.dumps({'id': 'bg-watch1', 'kind': bg.KIND_WATCH, 'pid': watched['pid'], 'pgid': 0}))
        guard, _ = self._make_guard(probe_file, only_comms=['mgt-bigpy'])
        for level, label in (('yellow', 'bg-watch1'), ('red', f'pgid={watched["pgrp"]}')):
            with self.subTest(level=level):
                found, = guard.analyze_disk_culprits(self._swarm(watched), now=100.0, level=level)
                self.assertEqual((found['throttle_eligible'], found['bg_hold'], found['attribution']['bg'], found['attribution']['label']),
                                 (True, '', None, label))
                found, = guard.analyze_disk_culprits([watched], now=100.0, level=level)  # One stuck process is no 长命令's.
                self.assertFalse(found['throttle_eligible'])
        with mock.patch.object(guard.disk_probe, 'poll', return_value=(68.0, False)):
            guard.check_shared_disk(self._swarm(watched), now=100.0)
            guard.check_shared_disk(self._swarm(watched), now=111.0)
        self.assertEqual(set(guard.throttler.active_pgrps()), {watched['pgrp']})

    def test_a_daemon_whose_command_line_could_not_be_read_once_is_not_taken_for_unprotected(self):
        probe_file = self.run_dir / 'probe-unread.dat'
        probe_file.write_bytes(b'ok\n')
        guard, _ = self._make_guard(probe_file, only_comms=['mgt-bigpy'], group_protected_cmd_patterns=['time.sleep(60)'])
        daemon = self._runaway()
        swarm, memo = self._swarm(daemon), guard.seen.setdefault((daemon['pid'], daemon['starttime']), {})
        with mock.patch.object(guard.reader, 'read', return_value=None):  # As when every slot is held by a stuck read.
            found, = guard.analyze_disk_culprits(swarm, now=100.0)
            self.assertEqual((found['throttle_eligible'], found['protected'], found['bg_hold']), (False, False, 'unreadable'))
            self.assertFalse(guard.is_group_protected(daemon, memo))
        self.assertNotIn('group_protected', memo)
        found, = guard.analyze_disk_culprits(swarm, now=101.0)
        self.assertEqual((found['throttle_eligible'], found['protected'], found['bg_hold']), (False, True, ''))
        self.assertTrue(guard.is_group_protected(daemon, memo))
        # One that has exited holds nothing up.
        with mock.patch.object(guard.reader, 'read', return_value=None):
            gone = [{**st, 'pid': st['pid'] + (1 << 24), 'pgrp': 1 << 24} for st in swarm]
            self.assertTrue(guard.analyze_disk_culprits(gone, now=102.0)[0]['throttle_eligible'])

    def _spawn_under_outer_wrapper(self, script, outer_bg_id, outer_marks, child_spec):
        """Run a small helper under a real ``covey-bg`` wrapper ``script`` that launches detached ``mgt-bigpy``
        children described by ``child_spec`` -> (outer_wrapper_proc, outer_bg_dir, {name: proc_stat_as_D})."""
        outer_dir = self.run_dir / 'outer-state' / 'runs' / f'om_{outer_bg_id}' / 'bg' / outer_bg_id
        outer_dir.mkdir(parents=True)
        ready_file = outer_dir / 'children.json'
        launcher = (
            'import json, os, subprocess, sys, time\n'
            'spec = json.loads(sys.argv[1])\n'
            'ready_path = sys.argv[2]\n'
            'procs, info = [], {}\n'
            'for item in spec:\n'
            '    base = os.environ.copy() if item.get("inherit", True) else {"PATH": os.environ.get("PATH", "")}\n'
            '    for k in item.get("unset", []):\n'
            '        base.pop(k, None)\n'
            '    base.update(item.get("env", {}))\n'
            '    p = subprocess.Popen(item["argv"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n'
            '                         start_new_session=item.get("new_session", True), env=base)\n'
            '    procs.append(p)\n'
            '    info[item["name"]] = p.pid\n'
            'with open(ready_path + ".tmp", "w") as f:\n'
            '    json.dump(info, f)\n'
            'os.replace(ready_path + ".tmp", ready_path)\n'
            'time.sleep(60)\n'
        )
        base_env = {k: v for k, v in os.environ.items() if k not in (*memguard.TASK_DIR_ENVS, *memguard.OWNER_ENVS)}
        outer_env = {**base_env, memguard.TASK_DIR_ENV: str(outer_dir.parents[1]), **outer_marks}
        wrapper = subprocess.Popen(
            [bg_cli.BASH_PATH, '-c', script, 'covey-bg', str(outer_dir),
             sys.executable, '-B', '-c', launcher, json.dumps(child_spec), str(ready_file)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=outer_env,
        )
        self.children.append(wrapper)
        deadline = time.monotonic() + 10
        while not ((outer_dir / 'pgid').exists() and ready_file.exists()) and time.monotonic() < deadline:
            time.sleep(0.02)
        outer_pgid = int((outer_dir / 'pgid').read_text().strip())
        self.pids.append(outer_pgid)
        raw_pids = json.loads(ready_file.read_text())
        stats = {}
        for name, pid in raw_pids.items():
            self.pids.append(pid)
            while (st := memguard.proc_stat(pid)) is None or st['comm'] != 'mgt-bigpy':
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(st, name)
            stats[name] = {**st, 'state': 'D', 'age': 5.0}
        return wrapper, outer_dir, stats

    def test_outer_bg_wrapper_does_not_hijack_child_explicit_env_markers_or_pollute_inner_wrappers(self):
        probe_file = self.run_dir / 'probe-outer-new.dat'
        probe_file.write_bytes(b'ok\n')
        state = self.run_dir / 'inner-state'
        tdir_exp = state / 'runs' / 'om_explicit'
        tdir_exp.mkdir(parents=True)
        tdir_only = state / 'runs' / 'om_task_only'
        (tdir_only / 'bg' / 'bg-sub01').mkdir(parents=True)
        (state / 'topics' / 'tid-42').mkdir(parents=True)
        (tdir_only / 'handoff.json').write_text(json.dumps({'job': {'fields': {'job_id': 9002, 'topic_id': 'tid-42'}}}))
        (state / 'topics' / 'tid-42' / 'topic.json').write_text(json.dumps({'topic_id': 'tid-42', 'topic_number': 4002}))

        prog = [self.prog('mgt-bigpy'), '-c', SLEEP]
        outer_marks = {
            memguard.OWNER_BG_ENV: 'bg-outer999',
            memguard.OWNER_TOPIC_ENV: 'T9999',
            memguard.OWNER_JOB_ENV: '#99999',
        }
        spec = [
            {
                'name': 'explicit_both',
                'argv': prog,
                'env': {
                    memguard.TASK_DIR_ENV: str(tdir_exp),
                    memguard.OWNER_BG_ENV: 'bg-e9eae8',
                    memguard.OWNER_TOPIC_ENV: 'T3237',
                    memguard.OWNER_JOB_ENV: '#23237',
                },
            },
            {
                'name': 'explicit_bg_only',
                'argv': prog,
                'inherit': False,
                'env': {memguard.OWNER_BG_ENV: 'bg-override'},
            },
            {
                'name': 'task_dir_only',
                'argv': prog,
                'inherit': False,
                'env': {memguard.TASK_DIR_ENV: str(tdir_only)},
            },
            {
                'name': 'scrubbed',
                'argv': prog,
                'inherit': False,
                'env': {},
            },
        ]
        _, outer_dir, stats = self._spawn_under_outer_wrapper(bg_cli.WRAPPER_SCRIPT, 'bg-outer999', outer_marks, spec)
        (tdir_only / 'bg' / 'bg-sub01' / 'bg.json').write_text(json.dumps({
            'id': 'bg-sub01', 'pgid': stats['task_dir_only']['pgrp'], 'pid': stats['task_dir_only']['pid'],
        }))

        guard, _ = self._make_guard(probe_file, only_comms=['mgt-bigpy'])
        procs = list(stats.values())

        red = {c['pgrp']: c for c in guard.analyze_disk_culprits(procs, now=100.0, level='red')}
        # 1. Explicit COVEY_OWNER_BG + COVEY_TASK_DIR must override the outer wrapper.
        exp_red = red[stats['explicit_both']['pgrp']]
        self.assertEqual(exp_red['attribution']['task_dir'], str(tdir_exp))
        self.assertEqual(exp_red['attribution']['bg'], 'bg-e9eae8')
        self.assertEqual(exp_red['attribution']['label'], 'T3237 / bg-e9eae8 / job-#23237')
        self.assertEqual((exp_red['bg_hold'], exp_red['throttle_eligible']), ('', True))

        # 2. Explicit COVEY_OWNER_BG alone must not inherit the outer wrapper's task_dir or topic/job.
        bg_only_red = red[stats['explicit_bg_only']['pgrp']]
        self.assertIsNone(bg_only_red['attribution']['task_dir'])
        self.assertEqual(bg_only_red['attribution']['bg'], 'bg-override')
        self.assertEqual(bg_only_red['attribution']['label'], 'bg-override')
        self.assertEqual((bg_only_red['bg_hold'], bg_only_red['throttle_eligible']), ('', True))

        # 3. Explicit COVEY_TASK_DIR alone (no COVEY_OWNER_BG) must not be claimed by the outer wrapper on red light.
        td_red = red[stats['task_dir_only']['pgrp']]
        self.assertEqual(td_red['attribution']['task_dir'], str(tdir_only))
        self.assertIsNone(td_red['attribution']['bg'])
        self.assertEqual(td_red['attribution']['label'], f"pgid={stats['task_dir_only']['pgrp']}")
        self.assertEqual((td_red['bg_hold'], td_red['throttle_eligible']), ('', False))

        # 4. A child with no markers at all still falls back cleanly to its enclosing outer wrapper.
        scrub_red = red[stats['scrubbed']['pgrp']]
        self.assertEqual(scrub_red['attribution']['task_dir'], str(outer_dir.parents[1]))
        self.assertEqual(scrub_red['attribution']['bg'], 'bg-outer999')
        self.assertEqual(scrub_red['attribution']['label'], 'T9999 / bg-outer999 / job-#99999')
        self.assertEqual((scrub_red['bg_hold'], scrub_red['throttle_eligible']), ('', True))

        # 5. On yellow light, task_dir_only resolves its own task files instead of outer bg-outer999.
        yellow = {c['pgrp']: c for c in guard.analyze_disk_culprits(procs, now=101.0, level='yellow')}
        td_yel = yellow[stats['task_dir_only']['pgrp']]
        self.assertEqual(td_yel['attribution']['task_dir'], str(tdir_only))
        self.assertEqual(td_yel['attribution']['label'], 'T4002 / bg-sub01 / job-#9002')
        exp_yel = yellow[stats['explicit_both']['pgrp']]
        self.assertEqual(exp_yel['attribution']['task_dir'], str(tdir_exp))
        self.assertEqual(exp_yel['attribution']['label'], 'T3237 / bg-e9eae8 / job-#23237')

        # Canonical COVEY_TASK_DIR always beats legacy LARK_BRIDGE_TASK_DIR regardless of environ ordering.
        fake_raw = b'LARK_BRIDGE_TASK_DIR=/outer/legacy\0COVEY_TASK_DIR=/inner/canonical\0'
        with mock.patch.object(guard.reader, 'read', return_value=fake_raw):
            self.assertEqual(guard.env_markers(12345)['task_dir'], '/inner/canonical')
        with mock.patch.object(guard.reader, 'read', return_value=b'LARK_BRIDGE_TASK_DIR=/legacy/only\0'):
            self.assertEqual(guard.env_markers(12345)['task_dir'], '/legacy/only')

        # 6. Inner new/old wrappers spawned under an outer wrapper keep clean labels without outer T9999/#99999 bleed.
        outer_dir2 = self.run_dir / 'outer-state2' / 'runs' / 'om_outer2' / 'bg' / 'bg-outer888'
        outer_dir2.mkdir(parents=True)
        inner_new_dir = state / 'runs' / 'om_nested' / 'bg' / 'bg-in-new'
        inner_old_dir = state / 'runs' / 'om_nested' / 'bg' / 'bg-in-old'
        inner_new_dir.mkdir(parents=True)
        inner_old_dir.mkdir(parents=True)
        wrappers_ready = outer_dir2 / 'wrappers.json'
        nested_code = (
            'import json, os, subprocess, sys, time\n'
            'bash, new_sc, old_sc, new_dir, old_dir, prog, sleep_code, ready = sys.argv[1:9]\n'
            'base = {"PATH": os.environ.get("PATH", ""), "COVEY_TASK_DIR": os.path.dirname(os.path.dirname(new_dir))}\n'
            'p1 = subprocess.Popen([bash, "-c", new_sc, "covey-bg", new_dir, prog, "-c", sleep_code],\n'
            '                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,\n'
            '                      env={**base, "COVEY_OWNER_BG": "bg-in-new"})\n'
            'p2 = subprocess.Popen([bash, "-c", old_sc, "covey-bg", old_dir, prog, "-c", sleep_code],\n'
            '                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,\n'
            '                      env=base)\n'
            'with open(ready + ".tmp", "w") as fh:\n'
            '    json.dump([p1.pid, p2.pid], fh)\n'
            'os.replace(ready + ".tmp", ready)\n'
            'time.sleep(60)\n'
        )
        outer2 = subprocess.Popen(
            [bg_cli.BASH_PATH, '-c', bg_cli.WRAPPER_SCRIPT, 'covey-bg', str(outer_dir2),
             sys.executable, '-B', '-c', nested_code, bg_cli.BASH_PATH, bg_cli.WRAPPER_SCRIPT, OLD_BG_WRAPPER,
             str(inner_new_dir), str(inner_old_dir), self.prog('mgt-bigpy'), SLEEP, str(wrappers_ready)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, memguard.TASK_DIR_ENV: str(outer_dir2.parents[1]), **outer_marks},
        )
        self.children.append(outer2)
        dl = time.monotonic() + 10
        while not ((outer_dir2 / 'pgid').exists() and wrappers_ready.exists()
                   and (inner_new_dir / 'pgid').exists() and (inner_old_dir / 'pgid').exists()) and time.monotonic() < dl:
            time.sleep(0.02)
        outer2_pgid = int((outer_dir2 / 'pgid').read_text().strip())
        in_new_pgid = int((inner_new_dir / 'pgid').read_text().strip())
        in_old_pgid = int((inner_old_dir / 'pgid').read_text().strip())
        self.pids.extend([outer2_pgid, *json.loads(wrappers_ready.read_text()), in_new_pgid, in_old_pgid])
        while ((st_new := memguard.proc_stat(in_new_pgid)) is None or st_new['comm'] != 'mgt-bigpy'
               or (st_old := memguard.proc_stat(in_old_pgid)) is None or st_old['comm'] != 'mgt-bigpy'):
            if time.monotonic() >= dl:
                break
            time.sleep(0.02)
        st_new_d = {**st_new, 'state': 'D', 'age': 5.0}
        st_old_d = {**st_old, 'state': 'D', 'age': 5.0}
        nested_red = {c['pgrp']: c for c in guard.analyze_disk_culprits([st_new_d, *self._swarm(st_old_d)], now=102.0, level='red')}
        self.assertEqual(nested_red[in_new_pgid]['attribution']['label'], 'bg-in-new')
        self.assertEqual((nested_red[in_new_pgid]['bg_hold'], nested_red[in_new_pgid]['throttle_eligible']), ('', True))
        self.assertEqual(nested_red[in_old_pgid]['attribution']['label'], 'bg-in-old')
        self.assertEqual((nested_red[in_old_pgid]['bg_hold'], nested_red[in_old_pgid]['throttle_eligible']), ('legacy', False))

    def test_outer_legacy_wrapper_keeps_protection_for_own_and_direct_children_only(self):
        probe_file = self.run_dir / 'probe-outer-old.dat'
        probe_file.write_bytes(b'ok\n')
        tdir_inner = self.run_dir / 'inner-state-old' / 'runs' / 'om_detached'
        tdir_inner.mkdir(parents=True)
        prog = [self.prog('mgt-bigpy'), '-c', SLEEP]
        spec = [
            {
                'name': 'detached_explicit',
                'argv': prog,
                'env': {
                    memguard.TASK_DIR_ENV: str(tdir_inner),
                    memguard.OWNER_BG_ENV: 'bg-detached1',
                    memguard.OWNER_TOPIC_ENV: 'T3237',
                    memguard.OWNER_JOB_ENV: '#23237',
                },
            },
            {
                'name': 'owned_scrubbed',
                'argv': prog,
                'inherit': False,
                'env': {},
            },
        ]
        outer_old, outer_dir, stats = self._spawn_under_outer_wrapper(OLD_BG_WRAPPER, 'bg-oldouter', {}, spec)

        # Direct child of a legacy wrapper that explicitly overrides COVEY_OWNER_BG/COVEY_TASK_DIR must STILL be held
        # because stopping it wakes the legacy wrapper's ``wait "$child"`` with rc 147.
        direct_dir = self.run_dir / 'direct-legacy' / 'runs' / 'om_dirleg' / 'bg' / 'bg-dirleg'
        direct_dir.mkdir(parents=True)
        other_tdir = self.run_dir / 'direct-legacy' / 'runs' / 'om_other'
        other_tdir.mkdir(parents=True)
        direct_wrap = subprocess.Popen(
            [bg_cli.BASH_PATH, '-c', OLD_BG_WRAPPER, 'covey-bg', str(direct_dir), self.prog('mgt-bigpy'), '-c', SLEEP],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            env={'PATH': os.environ.get('PATH', ''), memguard.TASK_DIR_ENV: str(other_tdir),
                 memguard.OWNER_BG_ENV: 'bg-overridden'},
        )
        self.children.append(direct_wrap)
        dl = time.monotonic() + 10
        while not (direct_dir / 'pgid').exists() and time.monotonic() < dl:
            time.sleep(0.02)
        direct_pgid = int((direct_dir / 'pgid').read_text().strip())
        self.pids.append(direct_pgid)
        while (st_direct := memguard.proc_stat(direct_pgid)) is None or st_direct['comm'] != 'mgt-bigpy':
            if time.monotonic() >= dl:
                break
            time.sleep(0.02)
        st_direct_d = {**st_direct, 'state': 'D', 'age': 5.0}

        guard, _ = self._make_guard(probe_file, only_comms=['mgt-bigpy'])
        culprits = {
            c['pgrp']: c for c in guard.analyze_disk_culprits(
                [stats['detached_explicit'], *self._swarm(stats['owned_scrubbed']), *self._swarm(st_direct_d)],
                now=100.0, level='red',
            )
        }
        # Detached grandchild with its own explicit markers is NOT falsely held by the outer legacy wrapper.
        det = culprits[stats['detached_explicit']['pgrp']]
        self.assertEqual(det['attribution']['label'], 'T3237 / bg-detached1 / job-#23237')
        self.assertEqual(det['attribution']['task_dir'], str(tdir_inner))
        self.assertEqual((det['bg_hold'], det['throttle_eligible']), ('', True))

        # Descendant without overriding markers keeps outer legacy wrapper's attribution and protection.
        own = culprits[stats['owned_scrubbed']['pgrp']]
        self.assertEqual(own['attribution']['bg'], 'bg-oldouter')
        self.assertEqual((own['bg_hold'], own['throttle_eligible']), ('legacy', False))

        # Direct child of a legacy wrapper keeps legacy hold even with overridden env markers.
        direct = culprits[direct_pgid]
        self.assertEqual(direct['attribution']['bg'], 'bg-overridden')
        self.assertEqual((direct['bg_hold'], direct['throttle_eligible']), ('legacy', False))
        self.assertIsNone(outer_old.poll())
        self.assertFalse((outer_dir / 'exit.json').exists())
        self.assertIsNone(direct_wrap.poll())
        self.assertFalse((direct_dir / 'exit.json').exists())


if __name__ == '__main__':
    unittest.main()
