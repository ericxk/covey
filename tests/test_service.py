from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from support import local_dirs, local_tempdir, lock_tempdir
from support.checkout import local_checkout
from covey.service.manager import Manager, instance_lock, is_owned, process_identity, read_json, register, runtime_environment, service_key, set_desired, terminate_owned
from covey.service.boot import boot_address, eligible, manager_health, mounted, watch
from covey.service.install import main as install_main, systemd_unit


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / 'old-state'
        self.state.mkdir()
        self.manager_root = self.root / 'services'
        self.manager = Manager(self.manager_root, base_delay=0, max_delay=0)
        self.addCleanup(self.stop_children)

    def stop_children(self):
        for child in self.manager.children.values():
            identity = process_identity(child.pid)
            if identity:
                terminate_owned(identity, timeout=1)
            child.wait(timeout=5)

    def register(self, code='import time; time.sleep(60)', profile='one', health_timeout=None, environment=None):
        return register(self.manager_root, self.state, [sys.executable, '-B', '-c', code],
                        workdir=self.root, profile=profile, health_timeout=health_timeout, environment=environment)

    def _free_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(('127.0.0.1', 0))
            return int(probe.getsockname()[1])

    def _matching_hub_pids(self, markers: tuple[str, ...]) -> list[int]:
        if not Path('/proc').is_dir():
            return []
        uid = os.getuid()
        found: list[int] = []
        for entry in os.listdir('/proc'):
            if not entry.isdigit():
                continue
            pid = int(entry)
            try:
                if os.stat(f'/proc/{pid}').st_uid != uid:
                    continue
                raw = Path(f'/proc/{pid}/cmdline').read_bytes()
            except OSError:
                continue
            text = raw.replace(b'\x00', b' ').decode('utf-8', errors='replace')
            if 'covey_hub.py' in text and any(marker in text for marker in markers):
                found.append(pid)
        return sorted(found)

    def _snapshot_real_state_entries(self, keys: tuple[str, ...] = ()) -> set[str]:
        if not local_dirs.real:
            return set()
        real_state = Path(local_dirs.real[0])
        if not real_state.is_dir():
            return set()
        entries: set[str] = set()
        for item in real_state.iterdir():
            if item.name == 'page':
                continue
            if not keys or any(key in item.name for key in keys):
                entries.add(item.name)
            if item.name in {'logs', 'db'} and item.is_dir():
                try:
                    children = list(item.iterdir())
                except FileNotFoundError:
                    continue
                for child in children:
                    if not keys or any(key in child.name for key in keys):
                        entries.add(f'{item.name}/{child.name}')
        return entries

    def status(self):
        return read_json(self.manager_root / 'status' / (service_key(self.state) + '.json'), {})

    def test_crash_restarts_beyond_old_failure_limit_without_touching_sessions(self):
        session = self.state / 'codex_session_id'
        session.write_text('original-session')
        manifest = self.register()
        pids = set()
        for _ in range(7):
            self.manager.reconcile(manifest)
            status = self.status()
            self.assertEqual(status['status'], 'running')
            pids.add(status['process']['pid'])
            os.kill(status['process']['pid'], signal.SIGKILL)
            self.manager.children[manifest['id']].wait(timeout=5)
            self.manager.reconcile(manifest)
            self.assertEqual(self.status()['status'], 'backoff')
        self.assertEqual(len(pids), 7)
        self.assertEqual(session.read_text(), 'original-session')

    def test_one_malformed_manifest_never_stops_the_others(self):
        import contextlib
        import io
        manifest = self.register()
        broken = self.manager_root / 'services' / '0-broken.json'
        broken.write_text('{"desired_state": "running"}')
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.manager.reconcile_all()
            self.manager.reconcile_all()
        self.assertEqual([line.split('] ', 1)[1] for line in said.getvalue().splitlines() if '0-broken' in line],
                         ["service 0-broken: 'id'"])  # Once, not at every pass (repo review E3).
        self.assertEqual(self.status()['status'], 'running')
        self.assertEqual(read_json(self.manager_root / 'errors' / broken.name)['error'], "'id'")
        self.assertTrue(is_owned(self.status()['process']))
        self.assertIn(manifest['id'], self.manager.children)

    def test_a_service_error_is_written_once_and_cleared_when_it_ends(self):
        # It was rewritten with fsync at every 2 s pass while it lasted and never removed, so the same error days
        # later went unlogged.
        import contextlib
        import io
        from covey.service.manager import save
        manifest = self.register()
        path = self.manager_root / 'services' / (manifest['id'] + '.json')
        error = self.manager_root / 'errors' / path.name
        said = io.StringIO()
        with contextlib.redirect_stdout(said), mock.patch('covey.service.manager.save', wraps=save) as saved:
            for _ in range(2):
                with mock.patch.object(Manager, 'reconcile', side_effect=RuntimeError('state has a live unmanaged PID')):
                    self.manager.reconcile_all()
                self.assertEqual(read_json(error)['error'], 'state has a live unmanaged PID')
            self.assertEqual([call.args[0] for call in saved.call_args_list], [error])
            self.manager.reconcile_all()
            self.assertFalse(error.exists())
            self.assertEqual(self.status()['status'], 'running')
            with mock.patch.object(Manager, 'reconcile', side_effect=RuntimeError('state has a live unmanaged PID')):
                self.manager.reconcile_all()
        self.assertEqual([line.split('] ', 1)[1] for line in said.getvalue().splitlines()
                          if 'unmanaged' in line], [f"service {manifest['id'][:8]}: state has a live unmanaged PID"] * 2)

    def test_a_disk_that_takes_no_writes_never_stops_the_manager(self):
        # 2026-11-18: the shared disk's quota filled; saving the service's error failed inside the handler of the
        # status write's failure, and the Manager ended, leaving the Bridge unsupervised.
        import contextlib
        import errno
        import io
        manifest = self.register()
        self.manager.reconcile_all()
        full = OSError(errno.EDQUOT, 'Disk quota exceeded')
        said = io.StringIO()
        with contextlib.redirect_stdout(said), mock.patch('covey.service.manager.save', side_effect=full):
            for _ in range(3):
                self.manager.reconcile_all()
        self.assertEqual([line.split('] ', 1)[1] for line in said.getvalue().splitlines()],
                         [f"service {manifest['id'][:8]}: [Errno {errno.EDQUOT}] Disk quota exceeded"])
        self.manager.reconcile_all()  # Writable again: the error is over.
        self.assertEqual(self.manager.reported, {})
        self.assertTrue(is_owned(self.status()['process']))
        # The loop: manager.json and a whole pass that fail are said once, and the loop goes on.
        passes, stop = [], self.manager.stop

        def failing_pass():
            passes.append(1)
            if len(passes) >= 3:
                stop.set()
            raise full
        said = io.StringIO()
        saves = iter([full] * 3 + [None] * 10)

        def save(*_args, **_kwargs):
            failure = next(saves)
            if failure:
                raise failure
        manager = Manager(self.root / 'another-root', interval=0)
        manager.stop = stop
        with contextlib.redirect_stdout(said), mock.patch('covey.service.manager.save', side_effect=save), \
                mock.patch.object(Manager, 'reconcile_all', side_effect=failing_pass), \
                mock.patch('covey.service.manager.signal.signal'):
            self.assertEqual(manager.run(), 0)
        self.assertEqual(len(passes), 3)
        lines = [line.split('] ', 1)[1] for line in said.getvalue().splitlines()]
        self.assertEqual([line for line in lines if 'quota' in line],
                         [f'manager.json not written: [Errno {errno.EDQUOT}] Disk quota exceeded',
                          f'manager pass failed: [Errno {errno.EDQUOT}] Disk quota exceeded'])

    def test_stop_is_durable_and_start_reenables(self):
        manifest = self.register()
        self.manager.reconcile(manifest)
        identity = self.status()['process']
        set_desired(self.manager_root, self.state, 'stopped')
        path = self.manager_root / 'services' / (manifest['id'] + '.json')
        self.manager.reconcile(read_json(path))
        self.assertFalse(is_owned(identity))
        replacement = Manager(self.manager_root)
        replacement.reconcile(read_json(path))
        self.assertEqual(self.status()['status'], 'stopped')
        set_desired(self.manager_root, self.state, 'running')
        self.manager.reconcile(read_json(path))
        self.assertTrue(is_owned(self.status()['process']))

    def test_manager_restart_adopts_live_process(self):
        manifest = self.register()
        self.manager.reconcile(manifest)
        identity = self.status()['process']
        Manager(self.manager_root).reconcile(manifest)
        self.assertEqual(self.status()['process'], identity)
        self.assertTrue(is_owned(identity))

    def test_unresponsive_health_restarts_without_changing_session(self):
        session = self.state / 'codex_session_id'
        session.write_text('preserved')
        manifest = self.register()
        manifest['health_timeout'] = .01
        self.manager.reconcile(manifest)
        identity = self.status()['process']
        self.manager.reconcile(manifest)
        time.sleep(.02)
        import contextlib
        import io
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.manager.reconcile(manifest)
        self.assertIn(f"pid={identity['pid']}: no health response for 0s, replacing it", said.getvalue())
        self.assertFalse(is_owned(identity))
        self.assertEqual(self.status()['status'], 'unresponsive')
        self.manager.reconcile(manifest)
        self.manager.reconcile(manifest)
        self.assertNotEqual(self.status()['process'], identity)
        self.assertEqual(session.read_text(), 'preserved')

    def test_degraded_subscriptions_do_not_kill_running_jobs(self):
        manifest = self.register()
        manifest['health_timeout'] = .01
        self.manager.reconcile(manifest)
        identity = self.status()['process']
        with mock.patch('covey.service.manager.query', return_value={'process': identity, 'status': 'degraded'}):
            self.manager.reconcile(manifest)
            time.sleep(.02)
            self.manager.reconcile(manifest)
        self.assertEqual(self.status()['process'], identity)
        self.assertTrue(is_owned(identity))
        self.assertEqual(self.status()['health']['status'], 'degraded')

    def test_live_unmanaged_pid_is_not_killed(self):
        manifest = self.register()
        (self.state / 'bridge.pid').write_text(str(os.getpid()))
        with self.assertRaisesRegex(RuntimeError, 'unmanaged'):
            self.manager.reconcile(manifest)
        self.assertIsNotNone(process_identity(os.getpid()))

    def test_profile_conflict_and_secret_environment_rejected(self):
        self.register()
        with self.assertRaisesRegex(ValueError, 'profile'):
            register(self.manager_root, self.root / 'other', [sys.executable, '-c', 'pass'], workdir=self.root, profile='one')
        with self.assertRaisesRegex(ValueError, 'non-secret'):
            register(self.manager_root, self.state, [sys.executable, '-c', 'pass'], workdir=self.root,
                     environment={'API_KEY': 'never-persist'})

    def test_manager_health_answers_only_its_own_user(self):
        import socket
        address = '\0lark-bridge-test-manager-health-' + str(os.getpid())
        server = socket.socket(socket.AF_UNIX)
        server.bind(address)
        thread = threading.Thread(target=self.manager.health_server, args=(server,), daemon=True)
        thread.start()
        self.addCleanup(server.close)
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.manager.stop.set)

        def read():
            until = time.monotonic() + 5
            while True:
                with socket.socket(socket.AF_UNIX) as client:
                    client.settimeout(3)
                    try:
                        client.connect(address)  # Refused until the server thread has started listening.
                    except ConnectionRefusedError:
                        if time.monotonic() > until:
                            raise
                        time.sleep(0.02)
                        continue
                    return client.recv(4096)

        self.assertEqual(json.loads(read())['process'], process_identity(os.getpid()))
        with mock.patch('covey.service.boot.os.getuid', return_value=os.getuid() + 1):
            self.assertEqual(read(), b'')  # Another user's peer gets nothing.

    def test_boot_asks_the_manager_where_and_as_core_process_does(self):
        # service/boot.py does not import the package (a NAS outage must not stop it), so it writes the Manager's
        # address and the health query again; they must stay core/process.py's.
        import socket
        from covey.core import process
        from covey.service import boot
        root = str(Path(self.manager_root).resolve())
        with mock.patch.object(boot, '_ask', return_value=None) as ask:
            boot.manager_health(root)
        ask.assert_called_once_with(process.socket_address('manager-' + process.service_key(Path(root))))
        name = 'test-boot-ask-' + str(os.getpid())
        server = socket.socket(socket.AF_UNIX)
        server.bind(process.socket_address(name))
        server.listen(2)
        self.addCleanup(server.close)

        def answer():
            for _ in range(2):
                connection, _ = server.accept()
                with connection:
                    connection.sendall(b'{"process": "same"}')

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        self.assertEqual(boot._ask(process.socket_address(name)), {'process': 'same'})
        self.assertEqual(process.query(name), {'process': 'same'})
        thread.join(3)

    def test_identity_rejects_reused_pid(self):
        identity = process_identity(os.getpid())
        identity['start_ticks'] = str(int(identity['start_ticks']) - 1)
        self.assertFalse(is_owned(identity))

    def test_bridge_settings_persist_and_secrets_and_manager_variables_do_not(self):
        environ = {'LARK_MASO_BRIDGE_PYTHON': '/nas/maso/venv/bin/python', 'LARK_MASO_BRIDGE_END_WAIT': '600',
                   'LARK_DSH_BRIDGE_CMD': '/opt/dsh', 'NEEKO_HOME': '/nas/neeko',  # Neeko Next's, retired.
                   'LARK_CLAUDE_BRIDGE_TRANSPORT': 'stream-json', 'LARK_BRIDGE_CODEX_SANDBOX': 'workspace-write',
                   'COVEY_MANAGED': '1', 'COVEY_REQUIRED_MOUNT': '/nas', 'COVEY_SERVICE_ROOT': '/nas/s',
                   'COVEY_APP_SECRET': 'never', 'COVEY_API_KEY': 'never', 'OPENCODE_DB_PATH': '/x', 'XDG_DATA_HOME': '/x',
                   'LLMGW_SERVICE_SECRET': 'never', 'ACME_API_KEY': 'never', 'ACME_API_KEY_FILE': '/x',
                   'DSH_HOME': '/nas/dsh', 'HOME': '/home/user',
                   'COVEY_TASK_DIR': '/nas/state/runs/om_x'}  # A task's marker: launched from a task's shell.
        self.assertEqual(set(runtime_environment(environ)), {
            'LARK_MASO_BRIDGE_PYTHON', 'LARK_MASO_BRIDGE_END_WAIT', 'LARK_DSH_BRIDGE_CMD',
            'LARK_CLAUDE_BRIDGE_TRANSPORT', 'LARK_BRIDGE_CODEX_SANDBOX', 'DSH_HOME'})
        with self.assertRaises(ValueError):
            register(self.manager_root, self.state, [sys.executable, '-c', 'pass'], workdir=self.root,
                     environment={'COVEY_APP_SECRET': 'never'})
        with self.assertRaises(ValueError):
            register(self.manager_root, self.state, [sys.executable, '-c', 'pass'], workdir=self.root,
                     environment={'LARK_MASO_BRIDGE_PYTHON': 'a\nb'})

    def test_systemd_stops_only_the_manager(self):
        # The Bridge and task runners are the Manager's children in the unit's cgroup: stopping or
        # restarting the unit must leave them for the next Manager to adopt.
        unit = systemd_unit(self.manager_root)
        self.assertIn("KillMode=process\n", unit)
        self.assertNotIn("control-group", unit)

    def test_proxy_settings_survive_a_clean_boot_environment(self):
        proxies = {'http_proxy': 'http://proxy.example:8118', 'HTTPS_PROXY': 'http://proxy.example:8118',
                   'no_proxy': 'localhost,.internal,127.0.0.1', 'NO_PROXY': 'localhost,.internal,127.0.0.1'}
        settings = runtime_environment({**proxies, 'API_KEY': 'never-persist', 'CODEX_THREAD_ID': 'unrelated'})
        observed = self.root / 'observed.json'
        script = ('import json,os,pathlib; pathlib.Path(' + repr(str(observed)) + ').write_text('
                  'json.dumps({k:os.environ.get(k) for k in ' + repr([*proxies, 'API_KEY', 'CODEX_THREAD_ID']) + '}))')
        manifest = register(self.manager_root, self.state, [sys.executable, '-B', '-c', script],
                            workdir=self.root, environment=settings)
        manifest = read_json(self.manager_root / 'services' / (manifest['id'] + '.json'))
        with mock.patch.dict(os.environ, local_dirs.own, clear=True):
            self.manager.reconcile(manifest)
        self.assertEqual(self.manager.children[manifest['id']].wait(timeout=5), 0)
        result = read_json(observed)
        self.assertEqual(result, {**proxies, 'API_KEY': None, 'CODEX_THREAD_ID': None})

    def test_credential_bearing_proxy_urls_are_not_saved_or_echoed(self):
        for value in ('http://user:PRIVATE_SENTINEL@proxy:8118',
                      'http://proxy:8118/?token=PRIVATE_SENTINEL',
                      'http://proxy:8118/#PRIVATE_SENTINEL', 'http://proxy:bad',
                      'http://proxy:8118\nPRIVATE_SENTINEL'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as error:
                    register(self.manager_root, self.state, [sys.executable, '-c', 'pass'],
                             workdir=self.root, environment={'HTTPS_PROXY': value})
                self.assertNotIn('PRIVATE_SENTINEL', str(error.exception))
        self.assertFalse((self.manager_root / 'services').exists())

    def test_instance_lock_and_boot_gate(self):
        sock = instance_lock('test-' + service_key(self.root))
        self.addCleanup(sock.close)
        self.assertIsNone(instance_lock('test-' + service_key(self.root)))
        cfg = {'enabled': True, 'devbox_id': 'test', 'pid1_entrypoint': '/platform/init.py', 'host_env': 'HOST_JOB_ID'}
        self.assertTrue(eligible(cfg, 1, ['/platform/init.py'], {'HOST_JOB_ID': 'test'}))
        for pid, argv, env in [(42, ['/platform/init.py'], {'HOST_JOB_ID': 'test'}),
                               (1, ['/other.py'], {'HOST_JOB_ID': 'test'}),
                               (1, ['/platform/init.py'], {'HOST_JOB_ID': 'other'}),
                               (1, ['/platform/init.py'], {'OTHER_JOB_ID': 'test'})]:
            self.assertFalse(eligible(cfg, pid, argv, env))
        # A config the hosting extension wrote without naming its variable starts nothing.
        self.assertFalse(eligible({**cfg, 'host_env': ''}, 1, ['/platform/init.py'], {'': 'test', 'HOST_JOB_ID': 'test'}))
        self.assertFalse(eligible({k: v for k, v in cfg.items() if k != 'host_env'}, 1, ['/platform/init.py'],
                                  {'HOST_JOB_ID': 'test'}))

    def test_configuration_change_restarts_exact_service(self):
        old = self.register(health_timeout=120)
        self.manager.reconcile(old)
        identity = self.status()['process']
        new = self.register()
        self.assertEqual(new['health_timeout'], 120)
        self.manager.reconcile(new)
        self.assertFalse(is_owned(identity))
        self.assertNotEqual(self.status()['process'], identity)

    def test_boot_watchdog_restarts_real_manager_and_adopts_service(self):
        from covey.core import local_paths

        local_tmp = local_tempdir()
        self.addCleanup(local_tmp.cleanup)
        isolated_home = Path(local_tmp.name) / 'isolated-home'
        isolated_home.mkdir(mode=0o700)
        lock_tmp = lock_tempdir()
        self.addCleanup(lock_tmp.cleanup)
        isolated_locks = Path(lock_tmp.name) / 'locks'
        isolated_locks.mkdir(mode=0o700)
        isolated_data = self.root / 'data'
        isolated_data.mkdir()
        hub_port = self._free_port()
        self.register(environment={
            'COVEY_DATA_HOME': str(isolated_data),
            'COVEY_LOCK_ROOT': str(isolated_locks),
            'COVEY_HUB_PORT': str(hub_port),
        })
        env_patch = mock.patch.dict(os.environ, {
            'HOME': str(isolated_home),
            'COVEY_DATA_HOME': str(isolated_data),
            'COVEY_LOCK_ROOT': str(isolated_locks),
            'COVEY_HUB_PORT': str(hub_port),
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)
        hosting = mock.patch('covey.service.boot.hosting_job', return_value='test-job')  # PID 1 may be another user's
        hosting.start()
        self.addCleanup(hosting.stop)
        config = self.root / 'boot.json'
        checkout = local_checkout()
        own_keys = (
            local_paths.data_key(isolated_data),
            local_paths.data_key(local_paths.data_home_for_service_root(self.manager_root)),
            local_paths.data_key(checkout.with_name(checkout.name + '-data')),
            service_key(self.state),
        )
        before_real_state = self._snapshot_real_state_entries(own_keys)
        config.write_text(json.dumps({'enabled': True, 'devbox_id': 'test-job',
            'root': str(self.manager_root), 'mountpoint': '/', 'watchdog_seconds': 30,
            'command': [sys.executable, '-B', str(checkout / 'bin/covey_service.py'),
                        '--root', str(self.manager_root), 'run', '--interval', '.1']}))
        stop = threading.Event()
        watcher = threading.Thread(target=watch, args=(config,), kwargs={'stop': stop, 'interval': .05})
        watcher.start()
        def wait_for(predicate):
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                value = predicate()
                if value:
                    return value
                time.sleep(.05)
            self.fail('watchdog recovery timed out')
        markers = (str(isolated_data), str(checkout))
        leaked_hubs: list[int] = []
        try:
            first = wait_for(lambda: manager_health(str(self.manager_root)))['process']
            # Keep tests isolated from host HOME so real Manager runs never probe or spawn the host memguard.
            first_env = Path(f"/proc/{first['pid']}/environ").read_bytes().split(b'\0')
            self.assertIn(f'HOME={isolated_home}'.encode(), first_env)
            # Its output goes to its host-local manager.log, which the Manager rotates.
            from covey.service import manager as svc_manager
            import shutil
            log = svc_manager.manager_log_path(self.manager_root)
            self.addCleanup(shutil.rmtree, log.parent, ignore_errors=True)
            self.assertEqual(Path(os.readlink(f"/proc/{first['pid']}/fd/2")).resolve(), log.resolve())
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            service = wait_for(lambda: self.status().get('process'))
            os.kill(first['pid'], signal.SIGKILL)
            second = wait_for(lambda: (h if (h := manager_health(str(self.manager_root)))
                                      and h['process'] != first else None))['process']
            second_env = Path(f"/proc/{second['pid']}/environ").read_bytes().split(b'\0')
            self.assertIn(f'HOME={isolated_home}'.encode(), second_env)
            self.assertNotEqual(second, first)
            self.assertTrue(is_owned(service))
            self.assertEqual(self.status()['process'], service)
            set_desired(self.manager_root, self.state, 'stopped')
            wait_for(lambda: self.status().get('status') == 'stopped')
            self.assertFalse(is_owned(service))
            # Repo review E3: manager.log said nothing; each Manager and what it did to the service is a line.
            said = log.read_text()
            release = checkout.name
            for line in (f"manager started pid={first['pid']} release={release}",
                         f"manager started pid={second['pid']} release={release}",
                         f"started pid={service['pid']} generation=1", f"pid={service['pid']}: stopping"):
                self.assertIn(line, said)
        finally:
            stop.set()
            watcher.join(timeout=5)
            health = manager_health(str(self.manager_root))
            if health:
                terminate_owned(health['process'], timeout=2)
            identity = self.status().get('process')
            if identity:
                terminate_owned(identity, timeout=1)
            leaked_hubs = self._matching_hub_pids(markers)
            for pid in leaked_hubs:
                ident = process_identity(pid)
                if ident:
                    terminate_owned(ident, timeout=2)
        self.assertEqual(leaked_hubs, [], f'test left covey_hub processes behind: {leaked_hubs}')
        self.assertEqual(self._snapshot_real_state_entries(own_keys) - before_real_state, set())

    def test_real_manager_hub_isolation_zero_escape_and_cleanup(self):
        import contextlib
        import shutil
        from covey.core import file_lock, local_paths
        from covey.service import hub_host

        checkout = local_checkout()

        def wait_until(predicate, timeout=15.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                value = predicate()
                if value:
                    return value
                time.sleep(0.05)
            return None

        # Case A: dummy non-bridge service under a real Manager with isolated HOME (on /dev/shm tmpfs when writable)
        # and no COVEY_DATA_HOME / COVEY_HUB_PORT must NOT spawn covey_hub.py, touch host ~/.local/state/covey/, or bind 18650.
        dummy_root = self.root / 'dummy-mgr'
        dummy_state = self.root / 'dummy-state'
        dummy_state.mkdir()
        register(dummy_root, dummy_state, [sys.executable, '-B', '-c', 'import time; time.sleep(60)'],
                 workdir=self.root, profile='dummy-hub-check')
        if Path('/dev/shm').is_dir() and os.access('/dev/shm', os.W_OK):
            shm_tmp = tempfile.TemporaryDirectory(dir='/dev/shm', prefix='covey-hub-iso-')
        else:
            shm_tmp = local_tempdir()
        self.addCleanup(shm_tmp.cleanup)
        shm_home = Path(shm_tmp.name) / 'shm-home'
        shm_home.mkdir(mode=0o700)
        default_data_key = local_paths.data_key(checkout.with_name(checkout.name + '-data'))
        own_keys_a = (
            default_data_key,
            local_paths.data_key(local_paths.data_home_for_service_root(dummy_root)),
            service_key(dummy_state),
        )
        before_real_a = self._snapshot_real_state_entries(own_keys_a)
        dummy_env = {**os.environ, 'HOME': str(shm_home)}
        for drop in ('COVEY_DATA_HOME', 'LARK_BRIDGE_DATA_HOME', 'COVEY_HUB_PORT', 'LARK_BRIDGE_HUB_PORT',
                     'COVEY_LOCK_ROOT', 'LARK_BRIDGE_LOCK_ROOT'):
            dummy_env.pop(drop, None)
        mgr_a = subprocess.Popen(
            [sys.executable, '-B', str(checkout / 'bin/covey_service.py'), '--root', str(dummy_root), 'run', '--interval', '.1'],
            env=dummy_env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        escaped_pids: list[int] = []
        new_real_a: set[str] = set()
        try:
            started_a = wait_until(lambda: (read_json(dummy_root / 'status' / (service_key(dummy_state) + '.json'), {}) or {}).get('process'))
            self.assertIsNotNone(started_a, 'dummy manager did not start its test service')
            time.sleep(0.4)
            escaped_pids = self._matching_hub_pids((str(checkout), str(checkout.with_name(checkout.name + '-data'))))
            new_real_a = self._snapshot_real_state_entries(own_keys_a) - before_real_a
        finally:
            mgr_ident = process_identity(mgr_a.pid)
            if mgr_ident:
                terminate_owned(mgr_ident, timeout=2)
            with contextlib.suppress(subprocess.TimeoutExpired):
                mgr_a.wait(timeout=5)
            svc_ident = (read_json(dummy_root / 'status' / (service_key(dummy_state) + '.json'), {}) or {}).get('process')
            if svc_ident:
                terminate_owned(svc_ident, timeout=2)
            for pid in self._matching_hub_pids((str(checkout), str(checkout.with_name(checkout.name + '-data')))):
                ident = process_identity(pid)
                if ident:
                    terminate_owned(ident, timeout=2)
            if local_dirs.real:
                real_state = Path(local_dirs.real[0])
                for pattern in (f'hub-{default_data_key}*', f'logs/service-{default_data_key}'):
                    for leftover in real_state.glob(pattern):
                        if leftover.is_dir():
                            shutil.rmtree(leftover, ignore_errors=True)
                        else:
                            leftover.unlink(missing_ok=True)
        self.assertEqual(escaped_pids, [], f'dummy service manager escaped covey_hub processes: {escaped_pids}')
        self.assertEqual(new_real_a, set(), f'dummy service manager wrote into host local state dir: {sorted(new_real_a)}')

        # Case B: a real bin/covey_bridge.py manifest under a real Manager with isolated data/lock/port and tmpfs HOME
        # launches covey_hub.py strictly on the ephemeral port and inside isolated HOME/XDG/lock dirs, then drains cleanly.
        lock_tmp = lock_tempdir()
        self.addCleanup(lock_tmp.cleanup)
        isolated_locks = Path(lock_tmp.name) / 'hub-locks'
        isolated_locks.mkdir(mode=0o700)
        isolated_data = self.root / 'hub-data'
        isolated_data.mkdir()
        hub_mgr_root = isolated_data / 'bridge-services'
        bridge_state = isolated_data / 'bot-state'
        bridge_state.mkdir()
        fake_bridge = self.root / 'fake-rel' / 'bin' / 'covey_bridge.py'
        fake_bridge.parent.mkdir(parents=True)
        fake_bridge.write_text('import time\ntime.sleep(60)\n', encoding='utf-8')
        ephemeral_port = self._free_port()
        register(
            hub_mgr_root, bridge_state, [sys.executable, '-B', str(fake_bridge)],
            workdir=self.root, profile='hub-iso-test',
            environment={
                'COVEY_DATA_HOME': str(isolated_data),
                'COVEY_LOCK_ROOT': str(isolated_locks),
                'COVEY_HUB_PORT': str(ephemeral_port),
            },
        )
        own_keys_b = (
            local_paths.data_key(isolated_data),
            default_data_key,
            service_key(bridge_state),
        )
        before_real_b = self._snapshot_real_state_entries(own_keys_b)
        env_b = {
            **os.environ,
            'HOME': str(shm_home),
            'COVEY_DATA_HOME': str(isolated_data),
            'COVEY_LOCK_ROOT': str(isolated_locks),
            'COVEY_HUB_PORT': str(ephemeral_port),
        }
        mgr_b = subprocess.Popen(
            [sys.executable, '-B', str(checkout / 'bin/covey_service.py'), '--root', str(hub_mgr_root), 'run', '--interval', '.1'],
            env=env_b, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        hub_pid = 0
        try:
            def ping_hub():
                try:
                    return hub_host.ping(isolated_data, lock_root=isolated_locks, timeout=0.5)
                except hub_host.Unreachable:
                    return None

            hub_status = wait_until(ping_hub, timeout=15.0)
            self.assertIsNotNone(hub_status, 'Manager did not start isolated covey_hub for covey_bridge.py manifest')
            self.assertEqual(hub_status['port'], ephemeral_port)
            self.assertNotEqual(hub_status['port'], 18650)
            hub_pid = int(hub_status['pid'])
            hub_env_entries = Path(f'/proc/{hub_pid}/environ').read_bytes().split(b'\0')
            self.assertIn(f'HOME={shm_home}'.encode(), hub_env_entries)
            self.assertIn(f'COVEY_DATA_HOME={isolated_data.resolve()}'.encode(), hub_env_entries)
            self.assertIn(f'COVEY_LOCK_ROOT={isolated_locks}'.encode(), hub_env_entries)
            if 'XDG_STATE_HOME' in os.environ:
                self.assertIn(f"XDG_STATE_HOME={os.environ['XDG_STATE_HOME']}".encode(), hub_env_entries)
            self.assertTrue(hub_host.ctrl_socket_path(isolated_data, isolated_locks).is_socket())
            self.assertTrue(hub_host.tunnel_socket_path(isolated_data, isolated_locks).is_socket())
            self.assertTrue((isolated_locks / file_lock._runtime_name(hub_host.lock_path(isolated_data, isolated_locks))).is_file())
            self.assertEqual(self._snapshot_real_state_entries(own_keys_b) - before_real_b, set())
        finally:
            mgr_b_ident = process_identity(mgr_b.pid)
            if mgr_b_ident:
                terminate_owned(mgr_b_ident, timeout=2)
            with contextlib.suppress(subprocess.TimeoutExpired):
                mgr_b.wait(timeout=5)
            svc_b_ident = (read_json(hub_mgr_root / 'status' / (service_key(bridge_state) + '.json'), {}) or {}).get('process')
            if svc_b_ident:
                terminate_owned(svc_b_ident, timeout=2)
            with contextlib.suppress(hub_host.Unreachable):
                hub_host.request_drain(isolated_data, lock_root=isolated_locks, drain_timeout=1.0, reason='test-cleanup')
            if hub_pid:
                wait_until(lambda: not process_identity(hub_pid), timeout=5.0)
            for pid in self._matching_hub_pids((str(isolated_data), str(checkout))):
                ident = process_identity(pid)
                if ident:
                    terminate_owned(ident, timeout=2)
        self.assertEqual(self._matching_hub_pids((str(isolated_data), str(checkout))), [])
        self.assertEqual(self._snapshot_real_state_entries(own_keys_b) - before_real_b, set())

    def test_the_manager_does_not_load_the_app_stack(self):
        # An import error anywhere in the app must not keep the supervising Manager from starting.
        loaded = subprocess.run([sys.executable, '-B', '-c', 'import sys, covey.service.manager; '
                                 'print(sorted(m for m in sys.modules if m.startswith("covey.app")))'],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60)
        self.assertEqual(loaded.stdout.strip(), '[]', loaded.stderr)

    def test_checking_a_running_service_does_not_load_the_app_stack(self):
        # The health check imported app/health.py at every pass: a release whose app stack fails to import stopped
        # the Manager that started or upgraded under it.
        manifest = self.register()
        self.manager.reconcile(manifest)
        with mock.patch.dict(sys.modules, {'covey.app': None, 'covey.app.health': None}):
            self.manager.reconcile(manifest)
        self.assertEqual((self.status()['status'], self.status()['health']), ('running', {'status': 'unavailable'}))

    def test_a_manager_log_that_cannot_be_opened_still_starts_the_manager(self):
        from covey.service.boot import manager_log
        blocked = self.root / 'file'
        blocked.write_text('')
        self.assertEqual(manager_log(str(blocked / 'services')), subprocess.DEVNULL)

    def test_the_manager_appends_its_own_output_to_its_log(self):
        log, repo = self.root / 'services' / 'manager.log', Path(__file__).resolve().parents[1]
        script = ('import sys; from pathlib import Path; from covey.service.manager import log_to; '
                  'log_to(Path(sys.argv[1])); print("out " + sys.argv[2], flush=True); '
                  'print("err " + sys.argv[2], file=sys.stderr, flush=True)')

        def child(target, label, output):
            return subprocess.run([sys.executable, '-B', '-c', script, str(target), label], cwd=repo, timeout=60,
                                  stdin=subprocess.DEVNULL, stdout=output, stderr=output)

        self.assertEqual(child(log, 'elsewhere', subprocess.DEVNULL).returncode, 0)  # An old watchdog's Manager.
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        with log.open('a') as already:  # ensure_manager and the new watchdog: no line twice.
            self.assertEqual(child(log, 'already', already).returncode, 0)
        self.assertEqual(log.read_text().splitlines(), ['out elsewhere', 'err elsewhere', 'out already', 'err already'])
        blocked = self.root / 'file'
        blocked.write_text('')
        kept = child(blocked / 'manager.log', 'kept', subprocess.PIPE)
        self.assertEqual((kept.returncode, kept.stdout, kept.stderr), (0, b'out kept\n', b'err kept\n'))

    def test_a_start_never_rotates_the_bridge_log_and_the_manager_says_what_it_did(self):
        # Repo review E3: the Manager rotated bridge.log at each of about 14 starts a day (4 copies: 10 hours),
        # and manager.log stayed empty: it never wrote a line.
        import contextlib
        import io
        import shutil
        from covey.core import local_paths
        manifest = self.register()
        local_dir = local_paths.bridge_logs_dir(self.state, probe_write=False)
        self.addCleanup(shutil.rmtree, local_dir, ignore_errors=True)
        console = local_dir / 'bridge-console.log'
        self.assertEqual(manifest['log'], str(console))  # An older Manager rotates this one at each start.
        bridge_log = local_paths.bridge_log(self.state, probe_write=False)
        bridge_log.parent.mkdir(parents=True, exist_ok=True)
        bridge_log.write_text('earlier lines\n')
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.manager.reconcile(manifest)
            first = self.status()['process']
            os.kill(first['pid'], signal.SIGKILL)
            self.manager.children[manifest['id']].wait(timeout=5)
            self.manager.reconcile(manifest)  # Backoff, then started again.
            self.manager.reconcile(manifest)
            second = self.status()['process']
            set_desired(self.manager_root, self.state, 'running', restart=True)
            self.manager.reconcile(read_json(self.manager_root / 'services' / (manifest['id'] + '.json')))
            third = self.status()['process']
        self.assertEqual(bridge_log.read_text(), 'earlier lines\n')
        self.assertEqual(sorted(p.name for p in local_dir.glob('bridge*')), ['bridge-console.log', 'bridge.log'])
        key = manifest['id'][:8]
        lines = [line.split('] ', 1)[1] for line in said.getvalue().splitlines()]
        self.assertEqual(lines, [
            f'service {key} started pid={first["pid"]} generation=1 release=-',
            f'service {key} pid={first["pid"]} exited rc=-9 (failure 1); starting again in 0s',
            f'service {key} started pid={second["pid"]} generation=1 release=-',
            f'service {key} pid={second["pid"]}: generation 1 -> 2, replacing it',
            f'service {key} started pid={third["pid"]} generation=2 release=-'])
        self.assertRegex(said.getvalue().splitlines()[0], r'^\[\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d\] ')

    def test_the_bridge_appends_its_own_log_and_says_its_generation_and_release(self):
        # Repo review E3: a Bridge run by a Manager writes <state>/bridge.log itself and rotates it by size; what the
        # Manager gave it as output keeps only what came before. Its first line names the generation and code.
        import shutil
        from covey.core import local_paths
        repo = Path(__file__).resolve().parents[1]
        work, services = self.root / 'work', self.root / 'services'
        work.mkdir()
        state = self.state.resolve()
        (services / 'services').mkdir(parents=True)
        (services / 'services' / (service_key(state) + '.json')).write_text(json.dumps({'generation': 7}))
        local_log = local_paths.bridge_log(state, probe_write=False)
        self.addCleanup(shutil.rmtree, local_log.parent, ignore_errors=True)
        local_log.parent.mkdir(parents=True, exist_ok=True)
        local_log.write_text('earlier lines\n')
        script = ('import sys, threading; from pathlib import Path; from unittest import mock; sys.path.insert(0, sys.argv[1]); '
                  'from covey.app.unified import UnifiedBridgeApp; from covey.core import locks; '
                  'app = UnifiedBridgeApp(script_path=Path(sys.argv[1]) / "bin/covey_bridge.py"); '
                  'stop = mock.patch.object(app, "init_target", side_effect=lambda ctx: sys.exit(f"card locks in {locks._cards}; "'
                  '"log kept by size: " + str(any(t.name == "bridge-log" for t in threading.enumerate())))); '
                  'direct = mock.patch("covey.feishu.sdk.lark_cli_direct"); '
                  'stop.start(); direct.start(); app.main(sys.argv[2:])')
        env = {**os.environ, 'COVEY_MANAGED': '1', 'COVEY_SERVICE_ROOT': str(services)}
        with (state / 'bridge-console.log').open('a') as console:
            subprocess.run([sys.executable, '-B', '-c', script, str(repo), '--state-dir',
                            str(state), '--workdir', str(work), '--profile', 'unit'],
                           cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=console, stderr=console, timeout=120)
        log = local_log.read_text()
        self.assertTrue(log.startswith('earlier lines\n'), log[:200])
        self.assertRegex(log, rf'\] bridge started pid=\d+ generation=7 release={repo.name}\n')
        # Its last words, after the Bridge took its log.
        self.assertIn(f'card locks in {state / "cards"}; log kept by size: True', log)
        self.assertNotIn('bridge started', (state / 'bridge-console.log').read_text())
        self.assertTrue((state / 'bridge.log').is_symlink())
        self.assertEqual((state / 'bridge.log').resolve(), local_log.resolve())

    def test_a_manager_whose_output_is_gone_still_replaces_the_bridge(self):
        from covey.service import manager
        manifest = self.register()
        self.manager.reconcile(manifest)
        first = self.status()['process']
        set_desired(self.manager_root, self.state, 'running', restart=True)
        with mock.patch.object(manager, 'print', side_effect=BrokenPipeError(32, 'Broken pipe'), create=True):
            self.manager.reconcile(read_json(self.manager_root / 'services' / (manifest['id'] + '.json')))
        self.assertFalse(is_owned(first))
        self.assertNotEqual(self.status()['process'], first)

    def test_the_bridge_log_is_rotated_by_size_into_ten_files(self):
        from covey.core import logs
        log = self.state / 'bridge.log'
        stop = threading.Event()
        stop.set()  # One check, then it returns.
        with mock.patch.object(logs, 'LOG_BYTES', 100):
            for n in range(12):
                log.write_text(str(n % 10) * 150)
                logs.keep_log(log, stop)
        self.assertEqual(sorted(p.name for p in self.state.glob('bridge.log.*')),
                         [f'bridge.log.{n}' for n in range(1, 10)])
        self.assertEqual((self.state / 'bridge.log.1').read_text(), '1' * 150)
        self.assertEqual(logs.LOG_KEEP, 9)

    def test_run_logs_before_the_manager_starts(self):
        from covey.service import manager
        order = []
        with mock.patch.object(manager, 'log_to', side_effect=lambda path: order.append(path)), \
                mock.patch.object(Manager, 'run', side_effect=lambda: order.append('run') or 0):
            self.assertEqual(manager.main(['--root', str(self.root / 'services'), 'run']), 0)
        self.assertEqual(order, [manager.manager_log_path(self.root / 'services'), 'run'])

    def test_boot_mount_gate_does_not_touch_unmounted_root(self):
        with mock.patch.object(Path, 'read_text', return_value='1 0 0:1 / / rw - overlay overlay rw\n'):
            self.assertFalse(mounted('/missing/data/services', '/missing/data'))
            self.assertFalse(mounted('/different/data', '/missing/data'))
            self.assertTrue(mounted('/data/services', '/'))

    def test_boot_address_resolves_symlink_config_and_blocks_duplicate_watch(self):
        real_dir = self.root / 'real-config'
        real_dir.mkdir()
        real_cfg = real_dir / 'boot.json'
        real_cfg.write_text(json.dumps({'enabled': True, 'devbox_id': 'test-job',
                                        'root': '/missing/services', 'mountpoint': '/missing'}))
        link_dir = self.root / 'symlink-home'
        link_dir.mkdir()
        (link_dir / 'cfg').symlink_to(real_dir)
        link_cfg = link_dir / 'cfg' / 'boot.json'
        self.assertEqual(boot_address(real_cfg), boot_address(link_cfg))
        stop = threading.Event()
        with mock.patch('covey.service.boot.hosting_job', return_value='test-job'):
            first = threading.Thread(target=watch, args=(real_cfg,), kwargs={'stop': stop, 'interval': .02})
            first.start()
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    from covey.service.boot import boot_health
                    if boot_health(link_cfg):
                        break
                    time.sleep(.02)
                self.assertIsNotNone(boot_health(link_cfg))
                dup_stop = threading.Event()
                second = threading.Thread(target=watch, args=(link_cfg,), kwargs={'stop': dup_stop, 'interval': .02})
                second.start()
                second.join(timeout=3)
                self.assertFalse(second.is_alive(), 'second watch through symlink must exit on singleton lock')
            finally:
                stop.set()
                first.join(timeout=3)

    def test_isolated_home_prevents_subprocess_from_touching_host_memguard(self):
        isolated_home = self.root / 'isolated-home'
        isolated_home.mkdir()
        repo = Path(__file__).resolve().parents[1]
        env = {**os.environ, 'HOME': str(isolated_home)}
        done = subprocess.run(
            [sys.executable, '-B', '-c',
             'from covey.service import memguard; print(memguard.HOME); print(memguard.ensure())'],
            cwd=repo, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.strip().splitlines()
        self.assertEqual(lines, [str(isolated_home), 'not_installed'])

    def test_installer_root_follows_service_root_unless_given(self):
        # Manager and doctor default to COVEY_SERVICE_ROOT; the installer must write the boot registration and its
        # receipt under the same root, and an explicit --root still wins. A hosting extension's mode (its MODES).
        chosen = []
        def install(root, args):
            chosen.append(root)
            return {'root': str(root)}
        hosting = SimpleNamespace(MODES={'platform-pid1': install}, add_arguments=lambda parser: None)
        with mock.patch('covey.service.install.extensions.hook', return_value=hosting), \
             mock.patch.dict(os.environ, {'COVEY_SERVICE_ROOT': str(self.manager_root)}), \
             mock.patch('builtins.print'):
            with mock.patch.object(sys, 'argv', ['covey_service_install.py', '--mode', 'platform-pid1']):
                install_main()
            with mock.patch.object(sys, 'argv', ['covey_service_install.py', '--mode', 'platform-pid1',
                                                 '--root', str(self.root / 'explicit')]):
                install_main()
        self.assertEqual(chosen, [self.manager_root.resolve(), (self.root / 'explicit').resolve()])

    def test_a_manager_started_from_a_turns_shell_leaves_that_turns_relay_behind(self):
        from covey.service import manager
        turn = {"COVEY_TASK_DIR": "/absolute/runs/t1", "LARK_BRIDGE_TASK_DIR": "/absolute/runs/t1", "CLAUDECODE": "1",
                "COVEY_TOPIC": "T1", "ANTHROPIC_BASE_URL": "http://127.0.0.1:41234",
                "ANTHROPIC_AUTH_TOKEN": "relay-placeholder", "ANTHROPIC_API_KEY": "",
                "CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY": "0", "AGY_LLM_GATEWAY_URL": "http://127.0.0.1:41235",
                "AGY_LLM_GATEWAY_API_KEY": "relay-placeholder", "KEEP_ME": "1",
                # The home's turn variables and <数据根>/bin first on PATH (core/home.py env): with them the Bridge's own
                # lark-cli calls went through 本机高危命令拦截's shim, which refused its images as a topic's.
                "COVEY_HOME": "/absolute/home", "COVEY_STATE": "/absolute/data/state", "COVEY_DATA_HOME": "/absolute/data",
                "PATH": "/absolute/data/bin:/usr/bin"}

        def started(environ):
            with mock.patch.dict(os.environ, {**environ, **local_dirs.own}, clear=True), \
                    mock.patch.object(manager, "instance_lock", return_value=mock.Mock()), \
                    mock.patch.object(manager.subprocess, "Popen") as popen:
                manager.ensure_manager(self.root / "manager-root")
                self.assertEqual(manager.manager_environment(self.root / "manager-root"), popen.call_args.kwargs["env"])
            return {name: value for name, value in popen.call_args.kwargs["env"].items() if name not in local_dirs.own}

        service = {"KEEP_ME": "1", "COVEY_DATA_HOME": "/absolute/data", "PATH": "/usr/bin"}
        self.assertEqual(started(turn), service)  # Before: all of the turn's, so every Harness used its relay.
        # The owner's own upstream inherited by the turn stays; outside a turn nothing is dropped.
        upstream = {**turn, "ANTHROPIC_BASE_URL": "https://upstream.example", "ANTHROPIC_AUTH_TOKEN": "sk-unit"}
        self.assertEqual(started(upstream), {"ANTHROPIC_BASE_URL": "https://upstream.example",
                                             "ANTHROPIC_AUTH_TOKEN": "sk-unit", "ANTHROPIC_API_KEY": "", **service})
        # A task runner of an older release set only the old spelling of its task directory.
        self.assertEqual(started({k: v for k, v in turn.items() if k != "COVEY_TASK_DIR"}), service)
        # Outside a turn the rest stays, but not the home's turn variables nor <数据根>/bin on PATH.
        shell = {k: v for k, v in turn.items() if not k.endswith("_TASK_DIR")}
        self.assertEqual(started(shell), {**{k: v for k, v in shell.items() if k not in ("COVEY_HOME", "COVEY_STATE", "COVEY_TOPIC")},
                                          "PATH": "/usr/bin"})

    def test_log_to_rotates_poisoned_inode_on_close_quota_error_and_falls_back_cleanly(self):
        import textwrap
        repo = Path(__file__).resolve().parents[1]
        log = self.state / 'bridge.log'
        log.write_text('stale-poisoned-line\n', encoding='utf-8')
        old_ino = log.stat().st_ino

        # Case A: close() on old inode raises EDQUOT -> log_to archives old file and retries once on a fresh inode.
        script_recover = textwrap.dedent("""\
            import errno, json, os, sys
            from pathlib import Path
            from unittest import mock
            from covey.core import process, storage_watch

            target = Path(sys.argv[1])
            bad_ino = int(sys.argv[2])
            real_close = os.close
            double = []

            def fake_close(fd):
                ino = None
                try:
                    ino = os.fstat(fd).st_ino
                except OSError:
                    double.append(fd)
                real_close(fd)
                if ino == bad_ino:
                    raise OSError(errno.EDQUOT, "Disk quota exceeded")

            with mock.patch.object(process.os, "close", side_effect=fake_close):
                process.log_to(target)
            print("recovered-after-log-to", flush=True)
            Path(sys.argv[3]).write_text(json.dumps({"double": double, "full": storage_watch.snapshot().get("full")}))
        """)
        report_file = self.root / 'log_to_recover.json'
        done = subprocess.run([sys.executable, '-B', '-c', script_recover, str(log), str(old_ino), str(report_file)],
                              cwd=repo, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads(report_file.read_text(encoding='utf-8'))
        self.assertEqual(report['double'], [])
        self.assertEqual(report['full']['error'], 'Disk quota exceeded')
        self.assertNotEqual(log.stat().st_ino, old_ino)
        self.assertIn('recovered-after-log-to', log.read_text(encoding='utf-8'))
        archived = sorted(self.state.glob('bridge.log.quota-*'))
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0].stat().st_ino, old_ino)

        # Case B: persistent EDQUOT across both attempts degrades gracefully without blocking startup.
        script_fallback = textwrap.dedent("""\
            import errno, os, sys
            from pathlib import Path
            from unittest import mock
            from covey.core import process

            real_close = os.close

            def always_fail(fd):
                real_close(fd)
                raise OSError(errno.EDQUOT, "Disk quota exceeded")

            with mock.patch.object(process.os, "close", side_effect=always_fail):
                process.log_to(Path(sys.argv[1]))
            print("still-started", flush=True)
        """)
        fallback_log = self.state / 'still-poisoned.log'
        fallback_log.write_text('x\n', encoding='utf-8')
        done_fb = subprocess.run([sys.executable, '-B', '-c', script_fallback, str(fallback_log)],
                                 cwd=repo, capture_output=True, text=True, timeout=60)
        self.assertEqual(done_fb.returncode, 0, done_fb.stderr)
        self.assertIn('still-started', done_fb.stdout)

    def test_open_log_fd_falls_back_to_devnull_and_swallows_close_error(self):
        import errno
        from covey.core import process as core_process, storage_watch

        storage_watch.reset()
        self.addCleanup(storage_watch.reset)
        target = self.state / 'child.log'
        with mock.patch.object(core_process.os, 'open', side_effect=OSError(errno.EDQUOT, 'Disk quota exceeded')):
            with core_process.open_log_fd(target) as fd:
                self.assertEqual(fd, subprocess.DEVNULL)
        self.assertEqual(storage_watch.snapshot()['full']['error'], 'Disk quota exceeded')

        storage_watch.reset()
        real_close = os.close
        closes = []

        def failing_close(fd):
            closes.append(fd)
            real_close(fd)
            raise OSError(errno.EDQUOT, 'Disk quota exceeded')

        with mock.patch.object(core_process.os, 'close', side_effect=failing_close):
            with core_process.open_log_fd(target) as fd:
                self.assertIsInstance(fd, int)
                self.assertGreaterEqual(fd, 0)
                opened_fd = fd
        self.assertIn(opened_fd, closes)
        self.assertEqual(storage_watch.snapshot()['full']['error'], 'Disk quota exceeded')

    def test_manager_rotation_and_close_errors_never_skip_health_check_or_start(self):
        import errno
        from covey.core import process as core_process, storage_watch
        from covey.service import boot, manager

        storage_watch.reset()
        self.addCleanup(storage_watch.reset)
        manifest = self.register()
        key = manifest['id']
        status_file = self.manager_root / 'status' / (key + '.json')
        console_log = Path(manifest['log'])

        # _start survives rotate_live EDQUOT + os.close EDQUOT on console log without dropping self.children[key].
        real_open, real_close = os.open, os.close
        log_fds: set[int] = set()

        def tracked_open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if Path(path) == console_log:
                log_fds.add(fd)
            return fd

        def quota_close(fd):
            is_log = fd in log_fds
            log_fds.discard(fd)
            real_close(fd)
            if is_log:
                raise OSError(errno.EDQUOT, 'Disk quota exceeded')

        with mock.patch.object(manager, 'rotate_live', side_effect=OSError(errno.EDQUOT, 'Disk quota exceeded')), \
                mock.patch.object(core_process.os, 'open', side_effect=tracked_open), \
                mock.patch.object(core_process.os, 'close', side_effect=quota_close):
            self.manager.reconcile(manifest)
        self.assertIn(key, self.manager.children)
        running_status = read_json(status_file)
        self.assertEqual(running_status['status'], 'running')
        identity = running_status['process']

        # _check_running still queries health even when rotate_live raises EDQUOT.
        with mock.patch.object(manager, 'rotate_live', side_effect=OSError(errno.EDQUOT, 'Disk quota exceeded')), \
                mock.patch.object(manager, 'query', return_value={'process': identity, 'status': 'ready'}) as asked:
            self.manager.reconcile(manifest)
        asked.assert_called_once_with('state-' + key, timeout=.5)
        self.assertEqual(read_json(status_file)['health'], {'process': identity, 'status': 'ready'})

        # ensure_manager falls back to DEVNULL when manager.log cannot open.
        with mock.patch.object(manager, 'instance_lock', return_value=mock.Mock()), \
                mock.patch.object(core_process.os, 'open', side_effect=OSError(errno.EDQUOT, 'Disk quota exceeded')), \
                mock.patch.object(manager.subprocess, 'Popen') as popen:
            manager.ensure_manager(self.root / 'ensure-root')
        self.assertEqual((popen.call_args.kwargs['stdout'], popen.call_args.kwargs['stderr']),
                         (subprocess.DEVNULL, subprocess.DEVNULL))

        # boot._ManagerWatch._start swallows close EDQUOT after Popen so child and spawned_at stay recorded.
        watch = boot._ManagerWatch()
        fake_child = mock.Mock(pid=9999)
        boot_status = {'state': 'starting', 'recoveries': 0}

        def boot_quota_close(fd):
            real_close(fd)
            raise OSError(errno.EDQUOT, 'Disk quota exceeded')

        with mock.patch.object(boot.subprocess, 'Popen', return_value=fake_child), \
                mock.patch.object(boot.os, 'close', side_effect=boot_quota_close):
            watch._start({'root': str(self.root / 'boot-mgr'), 'command': [sys.executable, '-c', 'pass']}, boot_status)
        self.assertIs(watch.child, fake_child)
        self.assertGreater(watch.spawned_at, 0)
        self.assertEqual(boot_status['recoveries'], 1)

    def test_keep_log_rotates_to_fresh_inode_and_rebinds_stdout_stderr(self):
        import textwrap
        repo = Path(__file__).resolve().parents[1]
        log = self.state / 'stream.log'
        ino_file = self.root / 'stream-before.ino'
        script = textwrap.dedent("""\
            import sys, threading
            from pathlib import Path
            from unittest import mock
            from covey.core import logs, process

            log = Path(sys.argv[1])
            process.log_to(log)
            print("x" * 150, flush=True)
            Path(sys.argv[2]).write_text(str(log.stat().st_ino), encoding="utf-8")
            stop = threading.Event()
            stop.set()
            with mock.patch.object(logs, "LOG_BYTES", 100):
                logs.keep_log(log, stop)
            print("fresh-stdout", flush=True)
            print("fresh-stderr", file=sys.stderr, flush=True)
        """)
        done = subprocess.run([sys.executable, '-B', '-c', script, str(log), str(ino_file)], cwd=repo,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        ino_before = int(ino_file.read_text(encoding='utf-8').strip())
        rotated = self.state / 'stream.log.1'
        self.assertTrue(rotated.is_file())
        self.assertEqual(rotated.stat().st_ino, ino_before, 'old inode must move to .1 instead of copytruncate')
        self.assertNotEqual(log.stat().st_ino, ino_before, 'active log must switch to a fresh inode')
        self.assertIn('x' * 150, rotated.read_text(encoding='utf-8'))
        fresh = log.read_text(encoding='utf-8')
        self.assertIn('fresh-stdout', fresh)
        self.assertIn('fresh-stderr', fresh)
        self.assertNotIn('fresh-stdout', rotated.read_text(encoding='utf-8'))

    def test_m1_p1_bridge_symlink_compat_old_deploy_liveness_edquot_and_health_dedup(self):
        import shutil
        from covey.core import health_scan, local_paths

        local_log = local_paths.bridge_log(self.state, probe_write=False)
        self.addCleanup(shutil.rmtree, local_log.parent, ignore_errors=True)
        legacy = self.state / 'bridge.log'
        legacy.write_text('old-pre-m1-line\n', encoding='utf-8')

        # Simulate M1 Bridge startup writing to host-local log and maintaining best-effort <state>/bridge.log symlink.
        # Run in a subprocess so log_to() dup2 on fd 1/2 does not alter the test runner's streams.
        work, services = self.root / 'work-m1', self.root / 'services-m1'
        work.mkdir()
        (services / 'services').mkdir(parents=True)
        (services / 'services' / (service_key(self.state.resolve()) + '.json')).write_text(json.dumps({'generation': 3}))
        env = {**os.environ, 'COVEY_MANAGED': '1', 'COVEY_SERVICE_ROOT': str(services)}
        repo = Path(__file__).resolve().parents[1]
        script = (
            "import sys; from pathlib import Path; from unittest import mock\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from covey.app.unified import UnifiedBridgeApp\n"
            "app = UnifiedBridgeApp(script_path=Path(sys.argv[1]) / 'bin/covey_bridge.py')\n"
            "def fake_init(ctx):\n"
            "    print('ready event_key=k1', flush=True)\n"
            "    print('ready event_key=k2', flush=True)\n"
            "    sys.exit(0)\n"
            "with mock.patch.object(app, 'init_target', side_effect=fake_init), \\\n"
            "     mock.patch('covey.feishu.sdk.lark_cli_direct'):\n"
            "    app.main(['--state-dir', sys.argv[2], '--workdir', sys.argv[3], '--profile', 'unit'])\n"
        )
        done = subprocess.run([sys.executable, '-B', '-c', script, str(repo), str(self.state.resolve()), str(work)],
                              cwd=work, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(local_log.is_file(), 'M1 Bridge must write bridge.log on host-local disk')
        self.assertTrue(legacy.is_symlink(), 'M1 Bridge must maintain <state>/bridge.log compat symlink')
        self.assertEqual(legacy.resolve(), local_log.resolve())
        backup = self.state / 'bridge.log.pre-m1'
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_text(encoding='utf-8'), 'old-pre-m1-line\n')

        # Old deploy_bridge.sh liveness check reads ONLY <state>/bridge.log and must pass through the symlink.
        old_lines = legacy.read_text(encoding='utf-8').splitlines()
        start_idx = next((i for i, ln in enumerate(old_lines) if 'bridge started pid=' in ln and f'release={repo.name}' in ln), None)
        self.assertIsNotNone(start_idx, f'old deploy_bridge.sh could not find start line via symlink: {old_lines}')
        self.assertGreaterEqual(sum('ready event_key=' in ln for ln in old_lines[start_idx + 1:]), 2)

        # health_scan.log_files must deduplicate symlink + real host-local file by (st_dev, st_ino).
        scanned, _problems = health_scan.log_files(self.state, since=0.0)
        inodes = {(p.stat().st_dev, p.stat().st_ino) for p in scanned}
        self.assertEqual(len(scanned), len(inodes), f'duplicate symlinked logs scanned: {scanned}')
        self.assertIn((local_log.stat().st_dev, local_log.stat().st_ino), inodes)

        # Best-effort symlink failure (EDQUOT on full NFS) must never break M1 Bridge startup.
        state_full = (self.root / 'full-nfs-state').resolve()
        state_full.mkdir()
        local_full = local_paths.bridge_log(state_full, probe_write=False)
        self.addCleanup(shutil.rmtree, local_full.parent, ignore_errors=True)
        full_script = (
            "import errno, os, sys; from pathlib import Path; from unittest import mock\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from covey.app.unified import UnifiedBridgeApp\n"
            "app = UnifiedBridgeApp(script_path=Path(sys.argv[1]) / 'bin/covey_bridge.py')\n"
            "with mock.patch.object(os, 'symlink', side_effect=OSError(errno.EDQUOT, 'Disk quota exceeded')), \\\n"
            "     mock.patch.object(app, 'init_target', side_effect=lambda ctx: sys.exit(0)), \\\n"
            "     mock.patch('covey.feishu.sdk.lark_cli_direct'):\n"
            "    app.main(['--state-dir', sys.argv[2], '--workdir', sys.argv[3], '--profile', 'unit'])\n"
        )
        done_full = subprocess.run([sys.executable, '-B', '-c', full_script, str(repo), str(state_full), str(work)],
                                   cwd=work, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done_full.returncode, 0, done_full.stderr)
        self.assertTrue(local_full.is_file())
        self.assertIn(f'release={repo.name}', local_full.read_text(encoding='utf-8'))

    def test_m1_p1_console_log_remap_boot_manager_log_and_memguard_migration(self):
        import shutil
        from covey.core import local_paths
        from covey.service import boot, install, manager, memguard

        # 1) Legacy default bridge-console.log in manifest auto-remaps to host-local; custom log stays untouched.
        expected_local_console = local_paths.bridge_logs_dir(self.state, probe_write=False) / manager.CONSOLE_LOG
        legacy_manifest = {'state_dir': str(self.state), 'log': str(self.state / manager.CONSOLE_LOG)}
        self.assertEqual(manager.effective_console_log(legacy_manifest), expected_local_console)
        custom_log = self.root / 'custom-console.log'
        custom_manifest = {'state_dir': str(self.state), 'log': str(custom_log)}
        self.assertEqual(manager.effective_console_log(custom_manifest), custom_log)

        # 2) install_login_watchdog writes manager_log into boot.json and boot.py prefers it.
        data_home = self.root / 'data-home'
        svc_root = data_home / 'bridge-services'
        svc_root.mkdir(parents=True)
        expected_mgr_log = local_paths.manager_log(data_home, probe_write=False)
        self.addCleanup(shutil.rmtree, expected_mgr_log.parent, ignore_errors=True)
        boot_cfg_dir = self.root / 'boot-cfg'
        boot_rc = self.root / '.bashrc'
        install.install_login_watchdog(svc_root, config_dir=boot_cfg_dir, login_rc=boot_rc, platform='linux')
        written_boot = json.loads((boot_cfg_dir / install.LOGIN_WATCHDOG_CONFIG).read_text(encoding='utf-8'))
        self.assertEqual(written_boot.get('manager_log'), str(expected_mgr_log))
        boot_log_target = self.root / 'custom-boot-logs' / 'manager.log'
        fd = boot.manager_log(svc_root, boot_log_target)
        try:
            self.assertNotEqual(fd, subprocess.DEVNULL)
            self.assertTrue(boot_log_target.is_file())
        finally:
            if isinstance(fd, int) and fd >= 0:
                os.close(fd)

        # 3) Legacy memguard.json pointing to network default migrates to host-local and moves outbox/*.json.
        legacy_mg = svc_root / 'memory-guard'
        (legacy_mg / 'outbox').mkdir(parents=True)
        (legacy_mg / 'outbox' / 'alert-1.json').write_text('{"kind":"warn"}\n', encoding='utf-8')
        mg_cfg = self.root / 'memguard.json'
        mg_cfg.write_text(json.dumps({'data_dir': str(legacy_mg), 'data_mount': '/mnt/net'}), encoding='utf-8')
        target_mg = local_paths.service_logs_dir(data_home, probe_write=False) / 'memory-guard'
        self.addCleanup(shutil.rmtree, target_mg.parent, ignore_errors=True)
        migrated = memguard.migrate_legacy_data_dir(
            {'data_dir': str(legacy_mg), 'data_mount': '/mnt/net'},
            legacy_default=legacy_mg,
            local_default=target_mg,
            is_network=True,
        )
        self.assertEqual(migrated['data_dir'], str(target_mg))
        self.assertEqual(migrated['data_mount'], memguard.mount_of(target_mg))
        self.assertTrue((target_mg / 'outbox' / 'alert-1.json').is_file())

    def test_deploy_bridge_sh_dual_candidate_log_after_start_and_rollback_fallback(self):
        import ast
        import shutil
        from covey.core import local_paths

        repo = Path(__file__).resolve().parents[1]
        script_text = (repo / 'scripts' / 'deploy_bridge.sh').read_text(encoding='utf-8')
        py_src = script_text.split("exec python3 -I - \"$ROOT\" \"$@\" <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
        tree = ast.parse(py_src)
        funcs = {node.name: ast.get_source_segment(py_src, node) for node in tree.body if isinstance(node, ast.FunctionDef)}
        ns = {'os': os, 'subprocess': subprocess, 'Path': Path, 'S': self.state.resolve()}
        for name in ('resolve_local_path', 'log_lines', 'log_after_start'):
            exec(funcs[name], ns)

        # 1) M1 target release: host-local bridge.log works even when <state>/bridge.log symlink is absent (EDQUOT).
        local_log = local_paths.bridge_log(self.state.resolve(), probe_write=False)
        self.addCleanup(shutil.rmtree, local_log.parent, ignore_errors=True)
        local_log.parent.mkdir(parents=True, exist_ok=True)
        local_log.write_text(
            '[2026-12-21T01:00:00+08:00] bridge started pid=111 generation=1 release=rel-m1-new\n'
            '[2026-12-21T01:00:01+08:00] ready event_key=k1\n',
            encoding='utf-8',
        )
        self.assertFalse((self.state / 'bridge.log').exists())
        start_line, after = ns['log_after_start']('rel-m1-new', release_dir=repo)
        self.assertIsNotNone(start_line)
        self.assertIn('release=rel-m1-new', start_line)
        self.assertEqual(len(after), 1)

        # 2) Rollback to a pre-M1 release (missing local_paths.py): degrades to <state>/bridge.log.
        pre_m1_release = self.root / 'pre-m1-release'
        pre_m1_release.mkdir()
        (self.state / 'bridge.log').write_text(
            '[2026-12-21T01:05:00+08:00] bridge started pid=222 generation=2 release=rel-pre-m1\n'
            '[2026-12-21T01:05:01+08:00] ready event_key=k1\n',
            encoding='utf-8',
        )
        rb_line, rb_after = ns['log_after_start']('rel-pre-m1', release_dir=pre_m1_release)
        self.assertIsNotNone(rb_line)
        self.assertIn('release=rel-pre-m1', rb_line)
        self.assertEqual(len(rb_after), 1)

    def test_network_runner_log_path_stuck_check_and_bridge_timing(self):
        import importlib.util
        import shutil
        from covey.app.turns import runner_spawn, stuck_check
        from covey.core import local_paths
        from covey.state import fs as state_fs

        state = self.state.resolve()
        run_dir = state / 'runs' / 'k-net-1'
        run_dir.mkdir(parents=True)
        local_logs_dir = local_paths.bridge_logs_dir(state, probe_write=False)
        self.addCleanup(shutil.rmtree, local_logs_dir, ignore_errors=True)

        with mock.patch.object(state_fs, 'is_network', return_value=True):
            runner_log = runner_spawn.runner_log_path(state, run_dir)
        self.assertEqual(runner_log, local_logs_dir / 'runs' / 'k-net-1.log')
        runner_log.parent.mkdir(parents=True, exist_ok=True)
        runner_log.write_text('2026-12-21 01:10:00 runner log line\n', encoding='utf-8')
        (run_dir / 'runner.json').write_text(json.dumps({
            'pid': 999999,
            'job_id': 42,
            'log_path': str(runner_log),
        }), encoding='utf-8')

        # stuck_check.facts reads runner.json["log_path"] rather than only run_dir/"runner.log".
        self.assertFalse((run_dir / 'runner.log').exists())
        found = stuck_check.facts(state, {'key': 'k-net-1', 'job_id': 42})
        self.assertTrue(any('runner log line' in line for line in found['log']), found)

        # scripts/bridge_timing.py reads runner.json["log_path"] and classifies runs/<key>.log as side=="runner".
        repo = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location('bridge_timing_mod', repo / 'scripts' / 'bridge_timing.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        paths_found = mod.log_files(state)
        self.assertIn(runner_log, paths_found)
        self.assertEqual(mod.read([runner_log]), [])  # plain line has no timing tag, and read never crashed
        runner_log.write_text(
            '[2026-12-21T01:10:00.000+08:00] timing job=#42 phase=turn_end elapsed_ms=120\n',
            encoding='utf-8',
        )
        rows = mod.read([runner_log])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][3], 'runner')

    def test_install_watchdog_no_lock_root_leak_boot_manager_log_validation_and_memguard_dry_run(self):
        import argparse
        import shutil
        from covey.core import env as cenv, file_lock, local_paths
        from covey.service import boot, install, memguard

        # 1) P1-1: install_login_watchdog restores COVEY_LOCK_ROOT when unset in caller's shell.
        data_home = self.root / 'leak-data'
        svc_root = data_home / 'bridge-services'
        (svc_root / 'services').mkdir(parents=True)
        lock_tmp = lock_tempdir()
        self.addCleanup(lock_tmp.cleanup)
        lock_root = Path(lock_tmp.name) / 'private-locks'
        lock_root.mkdir(mode=0o700)
        (svc_root / 'services' / 'svc1.json').write_text(json.dumps({
            'id': 'svc1',
            'desired_state': 'running',
            'environment': {file_lock.LOCK_ROOT_ENV: str(lock_root)},
        }), encoding='utf-8')
        expected_mgr_log = local_paths.manager_log(data_home, probe_write=False)
        self.addCleanup(shutil.rmtree, expected_mgr_log.parent, ignore_errors=True)
        cfg_dir = self.root / 'boot-no-leak'
        rc_file = self.root / '.bashrc-no-leak'
        saved = {k: os.environ.pop(k, None) for k in cenv.spellings(file_lock.LOCK_ROOT_ENV)}
        try:
            install.install_login_watchdog(svc_root, config_dir=cfg_dir, login_rc=rc_file, platform='linux')
            for k in cenv.spellings(file_lock.LOCK_ROOT_ENV):
                self.assertNotIn(k, os.environ, f'install_login_watchdog leaked {k} into os.environ')
            install.install_login_watchdog(svc_root, config_dir=cfg_dir, login_rc=rc_file, platform='linux')
            boot_cfg = json.loads((cfg_dir / install.LOGIN_WATCHDOG_CONFIG).read_text(encoding='utf-8'))
            self.assertNotIn('/usr/bin/env', boot_cfg['command'])
        finally:
            for k, prev in saved.items():
                if prev is not None:
                    os.environ[k] = prev

        # 2) P1-2: boot.manager_log rejects non-string, blank, and relative manager_log without crashing or touching cwd.
        for bad in (12345, True, ['x'], '   ', 'relative/manager.log'):
            fd = boot.manager_log(svc_root, bad)
            try:
                self.assertNotEqual(fd, subprocess.DEVNULL)
                self.assertTrue((svc_root / 'manager.log').is_file())
            finally:
                if isinstance(fd, int) and fd >= 0:
                    os.close(fd)
        self.assertFalse((Path.cwd() / '   ').exists())

        # 3) P1-3: memguard --dry-run must NOT create target dir or unlink legacy outbox/*.json,
        #    and overwriting an existing outbox file must never raise SystemExit.
        legacy_mg = svc_root / 'memory-guard'
        (legacy_mg / 'outbox').mkdir(parents=True)
        (legacy_mg / 'outbox' / 'alert-dry.json').write_text('{"kind":"warn"}\n', encoding='utf-8')
        dry_target = self.root / 'dry-target-mg'
        mg_cfg = self.root / 'dry-memguard.json'
        mg_cfg.write_text(json.dumps({
            'owner': memguard.OWNER,
            'data_dir': str(legacy_mg),
            'data_mount': '/mnt/net',
        }), encoding='utf-8')
        args = argparse.Namespace(
            dry_run=True, data_dir=None, default_data_dir=None, kill=None,
            search_kill_mib=None, group_kill_mib=None, group_protect=None,
            alert_levels_mib=None, rg_guard=None,
        )
        with mock.patch.object(memguard, 'CONFIG', mg_cfg), \
                mock.patch.object(memguard, '_resolve_default_data_dirs', return_value=(legacy_mg, dry_target, True)), \
                mock.patch('builtins.print'):
            memguard.cmd_enable(args)
        self.assertTrue((legacy_mg / 'outbox' / 'alert-dry.json').is_file(), '--dry-run must not unlink outbox')
        self.assertFalse(dry_target.exists(), '--dry-run must not create target data dir')

        real_target = self.root / 'real-target-mg'
        (real_target / 'outbox').mkdir(parents=True)
        existing_outbox = real_target / 'outbox' / 'existing.json'
        existing_outbox.write_text('{"existing":true}\n', encoding='utf-8')
        memguard._write_file_atomic(existing_outbox, b'{"updated":true}\n', 0o600)
        self.assertEqual(json.loads(existing_outbox.read_text(encoding='utf-8')), {'updated': True})
        migrated = memguard.migrate_legacy_data_dir(
            {'data_dir': str(legacy_mg), 'data_mount': '/mnt/net'},
            legacy_default=legacy_mg,
            local_default=real_target,
            is_network=True,
        )
        self.assertEqual(migrated['data_dir'], str(real_target))
        self.assertEqual(json.loads((real_target / 'outbox' / 'alert-dry.json').read_text(encoding='utf-8'))['kind'], 'warn')


tearDownModule = local_dirs.check


if __name__ == '__main__':
    unittest.main()
