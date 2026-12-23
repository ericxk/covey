#!/usr/bin/env python3
"""Install an explicit boot registration without changing platform init files: a systemd user unit, a launchd
user agent (service/launchd.py), a crontab @reboot entry, or a generic Linux login-shell watchdog
(``--mode login-watchdog`` for containers without systemd); platform-specific ways to host the Manager come from the
extension hook ``service_hosting`` (core/extensions.py: ``MODES`` name -> ``install(root, args)``,
``add_arguments(parser)``, optional ``auto_mode()``). ``--mode auto`` picks one: the hook's ``auto_mode()`` when
it names a mode, else launchd on macOS, else a systemd user service when the user manager answers, else crontab
``@reboot`` when ``crontab`` is available (unless ``--no-autostart``), else the Manager alone (started by
``covey_service.py launch``, not at boot). ``--status`` and ``--uninstall`` act on what ``--mode`` names."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import time

from covey.core import env as cenv
from covey.core import local_paths, extensions
from covey.core.file_lock import LOCK_ROOT_ENV, open_lock, runtime_locks_enabled
from covey.core.lock_root import adopt_lock_root
from covey.core.paths import entry_script, service_root
from covey.core.state import read_json, write_durable_json as save
from covey.service import boot, launchd


CORE_INSTALL_MODES = ('systemd', 'launchd', 'cron', 'login-watchdog', 'manager', 'auto')
RECEIPT_INSTALL_MODES = {
    'systemd-user': 'systemd',
    'systemd': 'systemd',
    'launchd': 'launchd',
    'cron': 'cron',
    'login-watchdog': 'login-watchdog',
    'manager': 'manager',
    'auto': 'auto',
}
RECEIPT_HOOK_SUFFIX = '-python-hook'
_UNSET = object()


def normalize_install_mode(
    receipt_mode: object,
    ext_modes: Iterable[str] = (),
    receipt_modes: Mapping[str, str] | None = None,
) -> str:
    """Map a ``boot-installation.json`` ``mode`` string to the CLI ``--mode`` accepted by ``covey_service_install.py``."""
    if not isinstance(receipt_mode, str):
        return ''
    raw = receipt_mode.strip()
    if not raw:
        return ''
    if raw in RECEIPT_INSTALL_MODES:
        return RECEIPT_INSTALL_MODES[raw]
    valid_ext = tuple(name for name in ext_modes if isinstance(name, str) and name)
    if raw in valid_ext:
        return raw
    if isinstance(receipt_modes, Mapping):
        mapped = receipt_modes.get(raw)
        if isinstance(mapped, str):
            mapped = mapped.strip()
            if mapped in valid_ext or mapped in CORE_INSTALL_MODES:
                return mapped
    # Match an extension CLI mode prefix on a hyphen boundary (e.g. "<ext>-pid1-python-hook" -> "<ext>-pid1").
    prefix_hits = [name for name in valid_ext if raw.startswith(name + '-')]
    if prefix_hits:
        return max(prefix_hits, key=len)
    if raw.endswith(RECEIPT_HOOK_SUFFIX) and len(raw) > len(RECEIPT_HOOK_SUFFIX):
        return raw.removesuffix(RECEIPT_HOOK_SUFFIX)
    return raw


def install_mode_for(receipt_mode: object, hosting=_UNSET) -> str:
    """Resolve ``receipt_mode`` to a ``covey_service_install.py --mode`` value using active ``service_hosting`` modes."""
    hook = extensions.hook('service_hosting') if hosting is _UNSET else hosting
    ext_modes = tuple(getattr(hook, 'MODES', {}) or ())
    receipt_modes = getattr(hook, 'RECEIPT_MODES', None)
    return normalize_install_mode(receipt_mode, ext_modes=ext_modes, receipt_modes=receipt_modes)


def systemd_unit(root):
    command = [sys.executable, '-B', str(entry_script('covey_service.py').resolve()), '--root', str(root), 'run']
    def quote(s):
        return '"' + str(s).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'
    return ('[Unit]\nDescription=Covey Manager\nAfter=network-online.target\n'
            'Wants=network-online.target\nStartLimitIntervalSec=0\n\n[Service]\nType=exec\n'
            'ExecStart=' + ' '.join(map(quote, command)) + '\nRestart=always\nRestartSec=10\n'
            # Only the Manager is stopped with the unit: the next Manager adopts the live Bridge, and
            # task runners finish on their own, as under a PID 1 hook.
            'UMask=0077\nKillMode=process\nTimeoutStopSec=30\n'
            'Environment=PYTHONDONTWRITEBYTECODE=1\n\n[Install]\nWantedBy=default.target\n')




UNIT = 'covey-manager.service'

MANAGER_NOTE = ('no boot hosting available here (no launchd, no user systemd): the Manager runs as a plain background '
                'process and does not start again after a reboot; run the install again after one')


def _run(run, argv, timeout=15):
    return run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def user_systemd_usable(run=subprocess.run):
    """Whether ``systemctl --user`` can reach a user manager here (a container may have the binary and no manager)."""
    if not shutil.which('systemctl'):
        return False
    try:
        return _run(run, ['systemctl', '--user', 'show-environment'], 5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def linger_hint(run=subprocess.run, user=None):
    """None when the user's services survive logout (or it cannot be told), else the command that enables it."""
    user = user or getpass.getuser()
    if not shutil.which('loginctl'):
        return None
    try:
        proc = _run(run, ['loginctl', 'show-user', user, '-p', 'Linger', '--value'], 5)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode == 0 and proc.stdout.strip() == 'no':
        return f'sudo loginctl enable-linger {user}'
    return None


def choose_mode(hosting, *, platform=None, systemd_usable=None, cron_usable=None, autostart=True):
    """(mode, why) for ``--mode auto``; the rules are in the module docstring."""
    platform = platform or sys.platform
    picked = getattr(hosting, 'auto_mode', lambda: None)()
    if picked and picked in getattr(hosting, 'MODES', {}):
        return picked, 'the extension hook applies here'
    if platform == 'darwin' and shutil.which('launchctl'):
        return 'launchd', 'macOS'
    if platform.startswith('linux') and (user_systemd_usable() if systemd_usable is None else systemd_usable):
        return 'systemd', 'a user systemd manager answers'
    if autostart and platform.startswith('linux') and (cron_available() if cron_usable is None else cron_usable):
        return 'cron', 'no systemd user manager; a crontab @reboot line starts the Manager'
    return 'manager', MANAGER_NOTE if autostart else 'autostart was declined (--no-autostart): ' + MANAGER_NOTE


CRON_MARK = '# covey-bridge-autostart'


def cron_available():
    return bool(shutil.which('crontab'))


def root_tag(root):
    """A short stable name of a service root: each root has its own crontab line, so a second Bridge on the machine
    does not replace the first one's."""
    return hashlib.sha256(str(Path(root).expanduser().resolve()).encode()).hexdigest()[:10]


def cron_line(root):
    command = [sys.executable, '-B', str(entry_script('covey_service.py').resolve()), '--root', str(root), 'run']
    log = local_paths.service_logs_dir(local_paths.data_home_for_service_root(root), probe_write=False) / 'cron-manager.log'
    return (f"@reboot cd / && (umask 077 && mkdir -p {shlex.quote(str(log.parent))}) && "
            f"PATH={shlex.quote(os.environ.get('PATH', ''))} {shlex.join(command)} "
            f">> {shlex.quote(str(log))} 2>&1 {CRON_MARK} {root_tag(root)}")


def _crontab(run, text=None):
    if text is None:
        done = _run(run, ['crontab', '-l'])
        return done.stdout if done.returncode == 0 else ''  # no crontab yet exits 1
    done = run(['crontab', '-'], input=text, capture_output=True, text=True, timeout=15, check=False)
    if done.returncode != 0:
        raise ValueError('crontab refused the new table: ' + ' '.join((done.stderr or '').split())[:200])
    return text


def _mine(line, root):
    """Whether a crontab line is the autostart of ``root`` (any root when None). A line from before the per-root tag
    ends with the bare mark; it counts for the root named in its command."""
    if CRON_MARK not in line:
        return False
    if root is None:
        return True
    tag = line.rsplit(CRON_MARK, 1)[1].strip()
    if tag:
        return tag == root_tag(root)
    return any(f"--root {shlex.quote(str(x))} run" in line for x in (root, Path(root).expanduser().resolve()))


def _without_mark(table, root=None):
    return ''.join(x for x in table.splitlines(True) if not _mine(x, root))


def cron_status(run=subprocess.run, root=None):
    return {'mode': 'cron', 'registered': any(_mine(x, root) for x in _crontab(run).splitlines())}


def install_cron(root, run=subprocess.run):
    line = cron_line(root)
    table = _without_mark(_crontab(run), root)
    _crontab(run, table + ('' if not table or table.endswith('\n') else '\n') + line + '\n')
    return {'mode': 'cron', 'autostart': True, 'line': line, 'reboot_verified': False}


def uninstall_cron(run=subprocess.run, root=None):
    table = _crontab(run)
    existed = any(_mine(x, root) for x in table.splitlines())
    if existed:
        _crontab(run, _without_mark(table, root))
    return {'mode': 'cron', 'removed': existed}


def systemd_status(run=subprocess.run):
    row = {'mode': 'systemd-user', 'unit': UNIT, 'registered': (Path.home() / '.config/systemd/user' / UNIT).is_file()}
    if not row['registered'] or not user_systemd_usable(run):
        return row
    row['enabled'] = _run(run, ['systemctl', '--user', 'is-enabled', UNIT]).stdout.strip() == 'enabled'
    row['active'] = _run(run, ['systemctl', '--user', 'is-active', UNIT]).stdout.strip() == 'active'
    return row


def install_systemd(root, activate, run=subprocess.run):
    if not Path('/run/systemd/system').is_dir():
        raise ValueError('systemd is not running on this host')
    folder = Path.home() / '.config/systemd/user'
    folder.mkdir(parents=True, exist_ok=True)
    unit = folder / UNIT
    unit.write_text(systemd_unit(root))
    run(['systemctl', '--user', 'daemon-reload'], check=True)
    if activate:
        run(['systemctl', '--user', 'enable', '--now', unit.name], check=True)
    result = {'mode': 'systemd-user', 'unit': str(unit), 'reboot_verified': False,
              'requires_linger_verification': True}
    hint = linger_hint(run)
    if hint:
        result['linger'] = False
        result['hint'] = 'user services stop at logout and do not start at boot until: ' + hint
    return result


def uninstall_systemd(run=subprocess.run):
    unit = Path.home() / '.config/systemd/user' / UNIT
    if user_systemd_usable(run):
        _run(run, ['systemctl', '--user', 'disable', '--now', unit.name], 30)
    existed = unit.exists()
    unit.unlink(missing_ok=True)
    if user_systemd_usable(run):
        _run(run, ['systemctl', '--user', 'daemon-reload'])
    return {'mode': 'systemd-user', 'unit': str(unit), 'removed': existed}


LOGIN_WATCHDOG_HOOK = 'covey_boot_watchdog.py'
LOGIN_WATCHDOG_CONFIG = 'boot.json'


def login_watchdog_dir(home: Path | None = None) -> Path:
    """Default local directory holding the standalone login-watchdog script and its boot.json."""
    return (Path(home) if home is not None else Path.home()) / '.config' / 'covey-service'


def _login_watchdog_paths(root=None, config_dir=None, login_rc=None) -> tuple[Path, Path, Path]:
    receipt = {}
    if root is not None and config_dir is None and login_rc is None:
        raw = read_json(Path(root).expanduser().resolve() / 'boot-installation.json', {})
        if isinstance(raw, dict) and raw.get('mode') == 'login-watchdog':
            receipt = raw
    base_dir = Path(config_dir).expanduser() if config_dir is not None else login_watchdog_dir()
    hook_path = Path(receipt['hook']) if receipt.get('hook') else (base_dir / LOGIN_WATCHDOG_HOOK)
    config_path = Path(receipt['config']) if receipt.get('config') else (base_dir / LOGIN_WATCHDOG_CONFIG)
    rc_path = (
        Path(login_rc).expanduser()
        if login_rc is not None
        else (Path(receipt['login_hook']) if receipt.get('login_hook') else (Path.home() / '.bashrc'))
    )
    return hook_path, config_path, rc_path


def install_login_watchdog(
    root,
    *,
    activate: bool = False,
    config_dir: Path | str | None = None,
    login_rc: Path | str | None = None,
    mountpoint: str = '',
    interpreter: Path | str | None = None,
    platform: str | None = None,
):
    """Install the generic Linux login-shell watchdog (independent boot.json + ~/.bashrc block) for containers without systemd."""
    effective_platform = platform or sys.platform
    if not effective_platform.startswith('linux'):
        raise ValueError('login-watchdog mode is only supported on Linux')
    root_path = Path(root).expanduser().resolve()
    py = Path(interpreter).resolve() if interpreter is not None else Path(sys.executable).resolve()
    named = runtime_locks_enabled()
    with cenv.preserve(LOCK_ROOT_ENV):
        adopt_lock_root(root_path)
        command = [str(py), '-B', str(entry_script('covey_service.py').resolve()), '--root', str(root_path), 'run']
        if runtime_locks_enabled():
            os.close(open_lock(root_path / 'config.lock'))
            if named:
                command = ['/usr/bin/env', LOCK_ROOT_ENV + '=' + cenv.get(LOCK_ROOT_ENV), *command]
    base_dir = Path(config_dir).expanduser() if config_dir is not None else login_watchdog_dir()
    base_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    hook_path = boot.install_standalone_hook(base_dir / LOGIN_WATCHDOG_HOOK)
    config_path = base_dir / LOGIN_WATCHDOG_CONFIG
    mgr_log = local_paths.manager_log(local_paths.data_home_for_service_root(root_path), probe_write=False)
    save(config_path, {
        'schema_version': 1,
        'enabled': True,
        'mode': 'login-watchdog',
        'root': str(root_path),
        'manager_log': str(mgr_log),
        'mountpoint': str(mountpoint or ''),
        'command': command,
        'watchdog_seconds': 120,
        'installed_at': time.time(),
        'installed_init_identity': boot.init_identity(),
    })
    rc_path = Path(login_rc).expanduser() if login_rc is not None else (Path.home() / '.bashrc')
    boot.write_login_block(rc_path, boot.login_block(py, hook_path, config_path))
    started = False
    if activate:
        existing = boot.boot_health(config_path)
        if not existing:
            boot.start_standalone_watchdog(py, hook_path, config_path)
            started = True
    return {
        'mode': 'login-watchdog',
        'hook': str(hook_path),
        'config': str(config_path),
        'login_hook': str(rc_path),
        'root': str(root_path),
        'autostart': True,
        'watchdog_started': started,
        'reboot_verified': False,
    }


def login_watchdog_status(root=None, config_dir=None, login_rc=None):
    """Report registration and live watchdog health for ``--mode login-watchdog``."""
    hook_path, config_path, rc_path = _login_watchdog_paths(root=root, config_dir=config_dir, login_rc=login_rc)
    cfg = read_json(config_path, {}) if config_path.is_file() else {}
    config_enabled = isinstance(cfg, dict) and cfg.get('enabled') is True
    login_registered = boot.has_login_block(rc_path, config_path)
    health = boot.boot_health(config_path) if config_path.is_file() else None
    timeout = cfg.get('watchdog_seconds', 120) if isinstance(cfg, dict) else 120
    running = bool(health and health.get('lag', 999) < timeout)
    registered = bool(hook_path.is_file() and config_path.is_file() and config_enabled and login_registered)
    return {
        'mode': 'login-watchdog',
        'registered': registered,
        'running': running,
        'login_hook_registered': login_registered,
        'hook': str(hook_path),
        'config': str(config_path),
        'login_hook': str(rc_path),
        'watchdog': health,
    }


def uninstall_login_watchdog(root=None, config_dir=None, login_rc=None):
    """Remove the login-shell watchdog block, config and standalone hook script, stopping a live standalone watchdog."""
    hook_path, config_path, rc_path = _login_watchdog_paths(root=root, config_dir=config_dir, login_rc=login_rc)
    stopped_pid = None
    if config_path.is_file():
        health = boot.boot_health(config_path)
        if isinstance(health, dict) and health.get('mode') == 'standalone':
            pid = health.get('pid')
            if isinstance(pid, int) and pid > 1 and pid != os.getpid():
                try:
                    os.kill(pid, signal.SIGTERM)
                    stopped_pid = pid
                except OSError:
                    stopped_pid = None
    removed_block = boot.remove_login_block(rc_path)
    removed_config = config_path.exists()
    config_path.unlink(missing_ok=True)
    removed_hook = hook_path.exists()
    hook_path.unlink(missing_ok=True)
    return {
        'mode': 'login-watchdog',
        'removed': bool(removed_block or removed_config or removed_hook),
        'removed_login_block': removed_block,
        'hook': str(hook_path),
        'config': str(config_path),
        'login_hook': str(rc_path),
        'stopped_pid': stopped_pid,
    }


def build_parser(hosting=_UNSET):
    """Build the CLI parser for ``covey_service_install.py`` and return ``(parser, hosting, modes)``."""
    parser = argparse.ArgumentParser(prog="covey_service_install.py", description=__doc__)
    # The same default as the Manager and doctor, so all three agree under COVEY_SERVICE_ROOT.
    parser.add_argument('--root', type=Path, default=service_root())
    if hosting is _UNSET:
        hosting = extensions.hook('service_hosting')
    modes = getattr(hosting, 'MODES', {})
    parser.add_argument('--mode', choices=[*modes, *CORE_INSTALL_MODES], required=True)
    parser.add_argument('--activate', action='store_true')
    parser.add_argument('--label', default=launchd.DEFAULT_LABEL, help='launchd label (launchd mode)')
    parser.add_argument('--no-autostart', action='store_true', help="with --mode auto: do not add a crontab @reboot line")
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--status', action='store_true', help='report the registration instead of installing')
    action.add_argument('--uninstall', action='store_true', help='remove the systemd unit, launchd agent, cron entry or login watchdog')
    if hosting is not None:
        hosting.add_arguments(parser)
    return parser, hosting, modes


def main(argv=None):
    parser, hosting, modes = build_parser()
    args = parser.parse_args(argv)
    root = args.root.expanduser().resolve()
    mode, why = args.mode, ''
    if mode == 'auto':
        mode, why = choose_mode(hosting, autostart=not args.no_autostart)
    if args.status or args.uninstall:
        if mode == 'manager' or mode in modes:
            raise ValueError(f'--status and --uninstall do not apply to mode {mode}')
        if mode == 'launchd':
            result = launchd.status(args.label) if args.status else launchd.uninstall(args.label)
        elif mode == 'cron':
            result = cron_status(root=root) if args.status else uninstall_cron(root=root)
        elif mode == 'login-watchdog':
            result = login_watchdog_status(root=root) if args.status else uninstall_login_watchdog(root=root)
        else:
            result = systemd_status() if args.status else uninstall_systemd()
        if args.uninstall:
            (root / 'boot-installation.json').unlink(missing_ok=True)
    else:
        if mode in modes:
            result = modes[mode](root, args)
        elif mode == 'launchd':
            result = launchd.install(root, args.label, activate=args.activate)
            save(root / 'boot-installation.json', result)
        elif mode == 'cron':
            result = install_cron(root)
            save(root / 'boot-installation.json', result)
        elif mode == 'login-watchdog':
            result = install_login_watchdog(root, activate=args.activate)
            save(root / 'boot-installation.json', result)
        elif mode == 'manager':
            result = {'mode': 'manager', 'autostart': False, 'note': why or MANAGER_NOTE, 'reboot_verified': False}
            save(root / 'boot-installation.json', result)
        else:
            result = install_systemd(root, args.activate)
            save(root / 'boot-installation.json', result)
        if args.mode == 'auto':
            result = {**result, 'auto': True, 'auto_reason': why}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from None
