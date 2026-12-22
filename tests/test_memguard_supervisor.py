"""The memory watchdog's supervisor (service/memguard.py daemon) and the Manager starting it.

In a module of its own because these two tests take about half of test_memguard's time: run in parallel
with the rules, the wrapper and the alerts, the slowest module of a full run ends sooner.
"""
from __future__ import annotations

import functools
import json
import os
from pathlib import Path
import pwd
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from support.memguard import GUARD, GuardCase, alive, kill_group, started_under
from support.processes import leftover_check

from covey.service import manager, memguard

setUpModule, tearDownModule = leftover_check(timeout=5)
# A watchdog has a session of its own: when the test process is killed (a run's timeout) no cleanup stops it, so it is
# told by the kernel, as its own worker is.
Popen = functools.partial(subprocess.Popen, preexec_fn=memguard.set_pdeathsig)


def gone(pid, seconds):
    """Whether ``pid`` stops running (a zombie counts as gone) within ``seconds``."""
    deadline = time.monotonic() + seconds
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    return not alive(pid)


class SupervisorCase(GuardCase):
    def daemon(self, config, env=None):
        proc = Popen([sys.executable, '-B', GUARD, 'daemon', '--config', str(config)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, env=env)
        self.children.append(proc)
        return proc

    def status(self, config, check, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = memguard.query(config, timeout=2)
            if st and check(st):
                return st
            time.sleep(0.3)
        return memguard.query(config, timeout=2)


class CleanupTests(SupervisorCase):
    """No watchdog of a test outlives it: two of a failed test's once ran for days, scanning /proc every second."""

    def test_a_failed_test_leaves_no_watchdog_even_one_it_had_not_noted(self):
        pids = []

        class Broken(SupervisorCase):
            def runTest(self):
                config, _ = self.config(interval_seconds=1.0, only_comms=['mgt-none'], container_alert_ratio=2.0)
                self.daemon(config)
                self.children.clear()
                found = self.status(config, lambda s: s.get('heartbeat'))
                pids.extend((found['pid'], found['worker']['pid']))
                self.fail('before its watchdog was noted')

        def by_hand(case, result):  # As a test driving another module's case does.
            case.setUp()
            try:
                case.runTest()
            except case.failureException as exc:
                result.failures.append((case, str(exc)))
            finally:
                case.tearDown()

        for drive in (Broken.run, by_hand):
            with self.subTest(drive=drive.__name__):
                pids.clear()
                result = unittest.TestResult()
                drive(Broken(), result)
                self.assertEqual((len(result.failures), len(result.errors)), (1, 0), result.errors)
                self.assertIn('before its watchdog was noted', result.failures[0][1])
                self.assertEqual(len(pids), 2)
                self.assertEqual([pid for pid in pids if alive(pid)], [])

    def test_nothing_but_a_process_a_test_started_is_ever_killed(self):
        with mock.patch.object(os, 'killpg') as killpg, mock.patch.object(os, 'kill') as kill:
            for pid in (-1, 0, 1):
                with self.assertRaises(ValueError):
                    kill_group(pid)
        self.assertEqual((killpg.call_count, kill.call_count), (0, 0))

    def test_a_killed_test_process_takes_its_watchdog_along(self):
        code = ('import json, time\n'
                'from test_memguard_supervisor import SupervisorCase\n'
                'case = SupervisorCase("daemon")\n'
                'case.setUp()\n'
                'config, _ = case.config(interval_seconds=1.0, only_comms=["mgt-none"], container_alert_ratio=2.0)\n'
                'case.daemon(config)\n'
                'found = case.status(config, lambda s: s.get("heartbeat"))\n'
                'print(json.dumps([found["pid"], found["worker"]["pid"]]), flush=True)\n'
                'time.sleep(60)\n')
        env = {**os.environ, 'TMPDIR': str(self.run_dir), 'BRIDGE_TEST_EXEC_TMPDIR': str(self.run_dir),
               'PYTHONPATH': os.pathsep.join(path for path in sys.path if path)}
        with subprocess.Popen([sys.executable, '-B', '-c', code], cwd=Path(__file__).parent, env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True) as killed:
            self.children.append(killed)
            pids = json.loads(killed.stdout.readline())
            self.assertEqual([alive(pid) for pid in pids], [True, True])
            killed.kill()
        self.assertEqual([gone(pid, 20) for pid in pids], [True, True])
        self.assertEqual(started_under(self.run_dir), [])


class SupervisorTests(SupervisorCase):
    def test_the_supervisor_restarts_its_worker_runs_once_and_takes_it_along(self):
        config, _ = self.config(interval_seconds=1.0, only_comms=['mgt-none'], container_alert_ratio=2.0)
        first = self.daemon(config)
        st = self.status(config, lambda s: s.get('heartbeat'))
        worker = st['worker']['pid']
        os.kill(worker, signal.SIGKILL)
        st = self.status(config, lambda s: s['restarts'] >= 1 and s['worker']['pid'] != worker
                         and s['heartbeat_age_s'] < 3, 30)
        self.assertGreaterEqual(st['restarts'], 1)
        self.assertEqual(self.daemon(config).wait(15), 0)  # A second one finds the first and leaves.
        self.assertEqual(memguard.query(config)['pid'], first.pid)
        worker = memguard.query(config)['worker']['pid']
        memguard.query(config, b'stop')
        self.assertEqual(first.wait(30), 0)
        self.assertTrue(gone(worker, 20))
        again = self.daemon(config)
        worker = self.status(config, lambda s: s.get('heartbeat'))['worker']['pid']
        again.kill()
        again.wait()
        # It dies with its supervisor: SIGTERM from PR_SET_PDEATHSIG, then out of the scan it is in. 20 s, not 5: a
        # slow CI runner once took longer (Python 3.10, 2026-11-16).
        self.assertTrue(gone(worker, 20))

    def test_the_manager_starts_an_enabled_watchdog_that_is_not_running(self):
        config, _ = self.config(interval_seconds=1.0, only_comms=['mgt-none'], container_alert_ratio=2.0)
        installed = self.run_dir / 'libexec' / 'memguard.py'
        installed.parent.mkdir()
        shutil.copy2(GUARD, installed)
        logged = []
        with mock.patch.dict(os.environ, {memguard.TASK_DIR_ENV: str(self.run_dir / 'runs' / 'om_x')}), \
                mock.patch.object(memguard, 'INSTALLED', installed), mock.patch.object(memguard, 'CONFIG', config), \
                mock.patch.dict(memguard._ensured, {'checked': -1e9, 'started': -1e9, 'child': None}), \
                mock.patch.object(memguard.subprocess, 'Popen', Popen), \
                mock.patch.object(manager, 'say', logged.append):
            manager.Manager(self.run_dir).ensure_memguard()
            child = memguard._ensured['child']
            self.children.append(child)
            self.assertEqual(logged, ['memory watchdog: started'])
            st = self.status(config, lambda s: s.get('heartbeat'))
            self.assertEqual(st['pid'], child.pid)
            environ = Path(f'/proc/{child.pid}/environ').read_bytes()
            # Not one of a task's leftovers. A boolean: a failure must not print the environment.
            self.assertFalse(memguard.TASK_DIR_ENV.encode() in environ, 'the watchdog carries a task marker')
            memguard._ensured['checked'] = -1e9
            self.assertEqual(memguard.ensure(), 'running')
            self.assertEqual(memguard.ensure(), 'waiting')  # Checked again 30 s later.
            memguard.query(config, b'stop')
            child.wait(30)
            config.write_text(json.dumps({**json.loads(config.read_text()), 'enabled': False}))
            memguard._ensured['checked'] = -1e9
            self.assertEqual(memguard.ensure(), 'disabled')
        self.assertIsNone(memguard.query(config))

    def test_symlink_config_shares_singleton_socket_and_normalizes_daemon_args(self):
        config, _ = self.config(interval_seconds=1.0, only_comms=['mgt-none'], container_alert_ratio=2.0)
        sandbox_home = self.run_dir / 'tmp' / 'agy-home-0123456789abcdef'
        (sandbox_home / '.config').mkdir(parents=True)
        (sandbox_home / '.config' / 'lark-bridge-service').symlink_to(config.parent)
        symlink_cfg = sandbox_home / '.config' / 'lark-bridge-service' / config.name
        self.assertEqual(memguard.socket_name(config), memguard.socket_name(symlink_cfg))

        first = self.daemon(config)
        st = self.status(config, lambda s: s.get('heartbeat'))
        self.assertEqual(st['config'], str(config.resolve()))
        # A second supervisor started through a symlinked sandbox HOME hits the same socket and exits immediately.
        dup = self.daemon(symlink_cfg)
        self.assertEqual(dup.wait(15), 0)
        self.assertEqual(memguard.query(symlink_cfg)['pid'], first.pid)
        memguard.query(config, b'stop')
        self.assertEqual(first.wait(30), 0)

        # Even if started directly via the symlink path under a sandbox HOME, cmd_daemon normalizes config and HOME.
        env = {**os.environ, 'HOME': str(sandbox_home)}
        via_link = self.daemon(symlink_cfg, env)
        try:
            st = self.status(config, lambda s: s.get('heartbeat'))
            self.assertEqual(st['pid'], via_link.pid)
            self.assertEqual(st['config'], str(config.resolve()))
            worker_pid = st['worker']['pid']
            worker_argv = Path(f'/proc/{worker_pid}/cmdline').read_bytes().split(b'\0')
            self.assertIn(str(config.resolve()).encode(), worker_argv)
            self.assertNotIn(str(symlink_cfg).encode(), worker_argv)
            worker_env = Path(f'/proc/{worker_pid}/environ').read_bytes().split(b'\0')
            expected_home = pwd.getpwuid(os.getuid()).pw_dir
            self.assertIn(f'HOME={expected_home}'.encode(), worker_env)
        finally:
            memguard.query(config, b'stop')
            via_link.wait(30)

    def test_sandbox_home_falls_back_to_real_home_and_spawn_daemon_uses_canonical_paths(self):
        real_dir = '/real/user/home'
        with mock.patch.object(memguard.pwd, 'getpwuid', return_value=SimpleNamespace(pw_dir=real_dir)):
            for prefix in ('agy-home-abc', 'agy-scratch-123', 'agy-account-xyz'):
                sandbox = f'/data/state/tmp/{prefix}'
                self.assertTrue(memguard.is_sandbox_home(sandbox))
                self.assertEqual(memguard.real_home(sandbox), Path(real_dir))
            self.assertTrue(memguard.is_sandbox_home(''))
            self.assertEqual(memguard.real_home(''), Path(real_dir))
            # Non-sandbox custom/isolated HOME must be preserved so tests stay isolated from host memguard.
            isolated = str(self.run_dir / 'isolated-home')
            self.assertFalse(memguard.is_sandbox_home(isolated))
            self.assertEqual(memguard.real_home(isolated), Path(isolated))

            config, _ = self.config()
            installed = self.run_dir / 'libexec' / 'memguard.py'
            installed.parent.mkdir()
            installed.write_text('# stub\n')
            sandbox_home = self.run_dir / 'tmp' / 'agy-home-fedcba9876543210'
            sandbox_home.mkdir(parents=True)
            link_installed = sandbox_home / 'memguard.py'
            link_config = sandbox_home / 'memguard.json'
            link_installed.symlink_to(installed)
            link_config.symlink_to(config)
            fake_env = {'PATH': os.environ.get('PATH', ''), 'HOME': str(sandbox_home),
                        memguard.TASK_DIR_ENV: '/state/runs/om_x'}
            with mock.patch.dict(os.environ, fake_env, clear=True), \
                    mock.patch.object(memguard, 'INSTALLED', link_installed), \
                    mock.patch.object(memguard, 'CONFIG', link_config), \
                    mock.patch.object(memguard.subprocess, 'Popen') as popen:
                memguard.spawn_daemon('/usr/bin/python3')
            argv = popen.call_args.args[0]
            env = popen.call_args.kwargs['env']
            self.assertEqual(argv, ['/usr/bin/python3', '-B', str(installed.resolve()), 'daemon',
                                    '--config', str(config.resolve())])
            self.assertEqual(env['HOME'], real_dir)
            self.assertNotIn(memguard.TASK_DIR_ENV, env)


if __name__ == '__main__':
    unittest.main()
