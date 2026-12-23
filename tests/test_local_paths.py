"""Tests for covey/core/local_paths.py: sandbox HOME stripping, XDG filtering, fallback order and macOS layout."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from support import local_dirs

from covey.core import local_paths, process
from covey.state import fs, place

REPO = Path(__file__).resolve().parent.parent


def _fs_info(
    path: Path | str,
    tier: str = "local",
    fstype: str = "ext4",
    readonly: bool = False,
    noexec: bool = False,
    volatile: bool = False,
    writable: bool = True,
    avail_bytes: int = 10 << 30,
    mountpoint: str = "/",
) -> fs.FsInfo:
    return fs.FsInfo(
        path=str(path),
        mountpoint=mountpoint,
        fstype=fstype,
        tier=tier,
        readonly=readonly,
        noexec=noexec,
        volatile=volatile,
        writable=writable,
        avail_bytes=avail_bytes,
    )


class RealHomeAndXdgFilterTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_strips_local_sandbox_home_to_linked_or_passwd_home(self):
        real_home_dir = self.root / "real-home"
        real_home_dir.mkdir()
        (real_home_dir / ".bashrc").write_text("# rc\n", encoding="utf-8")

        sandbox = self.root / "tmp" / "agy-home-deadbeef"
        sandbox.mkdir(parents=True)
        (sandbox / ".bashrc").symlink_to(real_home_dir / ".bashrc")

        # Even though sandbox itself lives on a writable local disk, real_home strips it.
        mountinfo = self.root / "mountinfo"
        mountinfo.write_text("1 1 0:1 / / rw - ext4 /dev/sda1 rw\n", encoding="utf-8")
        got = local_paths.real_home({"HOME": str(sandbox)}, mountinfo=mountinfo)
        self.assertEqual(got, real_home_dir)

        # Bare sandbox without links falls back to passwd home.
        bare_sandbox = self.root / "tmp" / "agy-scratch-1234"
        bare_sandbox.mkdir(parents=True)
        pw_home = self.root / "pw-home"
        pw_home.mkdir()
        with mock.patch("covey.core.private_home.pwd.getpwuid", return_value=mock.Mock(pw_dir=str(pw_home))), \
                mock.patch("covey.core.local_paths.pwd.getpwuid", return_value=mock.Mock(pw_dir=str(pw_home))):
            self.assertEqual(local_paths.real_home({"HOME": str(bare_sandbox)}, mountinfo=mountinfo), pw_home)

    def test_network_home_falls_back_to_local_passwd_home(self):
        net_home = self.root / "nfs-home"
        pw_home = self.root / "local-pw-home"
        pw_home.mkdir()
        mountinfo = self.root / "mountinfo"
        mountinfo.write_text(
            f"1 1 0:1 / / rw - ext4 /dev/sda1 rw\n2 1 0:2 / {net_home} rw - nfs4 server:/ rw\n",
            encoding="utf-8",
        )
        with mock.patch("covey.core.local_paths.pwd.getpwuid", return_value=mock.Mock(pw_dir=str(pw_home))):
            got = local_paths.real_home({"HOME": str(net_home / "alice")}, mountinfo=mountinfo)
        self.assertEqual(got, pw_home)

    def test_real_home_returns_none_when_home_and_passwd_are_network_or_readonly(self):
        net_root = self.root / "nfs-only"
        ro_root = self.root / "ro-local"
        ro_root.mkdir()
        mountinfo = self.root / "mountinfo"
        mountinfo.write_text(
            f"1 1 0:1 / / rw - ext4 /dev/sda1 rw\n"
            f"2 1 0:2 / {net_root} rw - nfs4 server:/ rw\n"
            f"3 1 0:3 / {ro_root} ro - ext4 /dev/sda2 rw\n",
            encoding="utf-8",
        )
        net_home = net_root / "user-a"
        net_pw = net_root / "user-b"
        ro_home = ro_root / "user-c"

        # Same path on network mount.
        with mock.patch("covey.core.local_paths.pwd.getpwuid", return_value=mock.Mock(pw_dir=str(net_home))):
            self.assertIsNone(local_paths.real_home({"HOME": str(net_home)}, mountinfo=mountinfo))

        # Distinct HOME and pw_dir both on network mount.
        with mock.patch("covey.core.local_paths.pwd.getpwuid", return_value=mock.Mock(pw_dir=str(net_pw))):
            self.assertIsNone(local_paths.real_home({"HOME": str(net_home)}, mountinfo=mountinfo))

        # Network HOME + read-only local pw_dir, and read-only HOME + read-only pw_dir.
        with mock.patch("covey.core.local_paths.pwd.getpwuid", return_value=mock.Mock(pw_dir=str(ro_home))):
            self.assertIsNone(local_paths.real_home({"HOME": str(net_home)}, mountinfo=mountinfo))
            self.assertIsNone(local_paths.real_home({"HOME": str(ro_home)}, mountinfo=mountinfo))

        # resolve_local_roots cleanly falls back off network/read-only homes onto a local candidate.
        fake_var_tmp = self.root / "var-tmp"
        fake_var_tmp.mkdir()
        orig_linux = local_paths._linux_candidates

        def patched_candidates(kind, env, resolved_home, cur_uid):
            return [
                local_paths._Candidate(
                    fake_var_tmp / item.path.name if str(item.path).startswith("/var/tmp/") else item.path,
                    item.allow_unsticky_parent,
                    item.min_bytes,
                    item.allow_memory,
                    item.warning,
                )
                for item in orig_linux(kind, env, resolved_home, cur_uid)
            ]

        with (
            mock.patch("covey.core.local_paths.pwd.getpwuid", return_value=mock.Mock(pw_dir=str(net_pw))),
            mock.patch("covey.core.local_paths._linux_candidates", side_effect=patched_candidates),
        ):
            roots = local_paths.resolve_local_roots(
                environ={"HOME": str(net_home)},
                mountinfo=mountinfo,
                platform="linux",
                probe_write=False,
            )
        self.assertEqual(roots.state_root, fake_var_tmp / f"covey-state-u{os.getuid()}")
        self.assertEqual(roots.cache_root, fake_var_tmp / f"covey-cache-u{os.getuid()}")
        self.assertEqual(roots.state_fs.tier, "local")
        self.assertEqual(roots.cache_fs.tier, "local")

    def test_is_polluted_xdg_blocks_task_shell_sandbox_and_relative_values(self):
        task_dir = str(self.root / "runs" / "main-abc")
        env = {"COVEY_TASK_DIR": task_dir}
        self.assertTrue(local_paths.is_polluted_xdg("", env))
        self.assertTrue(local_paths.is_polluted_xdg("relative/cache", env))
        self.assertTrue(local_paths.is_polluted_xdg(task_dir + "/cache", env))
        self.assertTrue(local_paths.is_polluted_xdg(task_dir + "/custom", env))
        self.assertTrue(local_paths.is_polluted_xdg(str(self.root / "tmp" / "agy-home-1" / ".cache"), {}))
        self.assertTrue(local_paths.is_polluted_xdg(str(self.root / "runs" / "job-9" / "cache"), {}))
        self.assertTrue(local_paths.is_polluted_xdg(str(self.root / "runs" / "job-9" / "tmp"), {}))

        # Clean local XDG and sibling prefix paths must be accepted.
        self.assertFalse(local_paths.is_polluted_xdg(str(self.root / "runs" / "main-abc2" / "xdg"), env))
        self.assertFalse(local_paths.is_polluted_xdg(str(self.root / "user-cache"), env))
        self.assertFalse(local_paths.is_polluted_xdg("/srv/runs/.cache", {}))


class PrivateDirAndUnstickyTmpTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_unsticky_world_writable_parent_requires_opt_in_and_blocks_symlink_and_wide_mode(self):
        unsticky = self.root / "unsticky-tmp"
        unsticky.mkdir()
        # Explicitly clear sticky bit and make world-writable (0777), matching container /tmp.
        os.chmod(unsticky, 0o777)
        actual_mode = stat.S_IMODE(os.stat(unsticky).st_mode)
        if not (actual_mode & 0o022) or (actual_mode & stat.S_ISVTX):
            self.skipTest("filesystem ignored chmod 0777 without sticky bit")

        target = unsticky / "covey-state-u1"
        with self.assertRaises(ValueError):
            local_paths.ensure_private_dir(target, allow_unsticky_parent=False)

        created = local_paths.ensure_private_dir(target, allow_unsticky_parent=True, probe_write=True)
        self.assertEqual(created, target)
        self.assertEqual(stat.S_IMODE(os.lstat(target).st_mode), 0o700)
        # Probe file must be cleaned up.
        self.assertEqual(list(target.iterdir()), [])

        # Symlink hijacking under unsticky /tmp must be refused via O_NOFOLLOW without writing to victim.
        victim = self.root / "victim"
        victim.mkdir(mode=0o700)
        hijack = unsticky / "covey-hijack"
        hijack.symlink_to(victim)
        with self.assertRaises(OSError):
            local_paths.ensure_private_dir(hijack, allow_unsticky_parent=True, probe_write=True)
        self.assertEqual(list(victim.iterdir()), [])

        # Pre-existing wide-permission directory under shared parent must be refused.
        wide = unsticky / "covey-wide"
        wide.mkdir()
        os.chmod(wide, 0o755)
        with self.assertRaises(ValueError):
            local_paths.ensure_private_dir(wide, allow_unsticky_parent=True, probe_write=True)

    def test_owner_private_home_directory_tightens_mode_to_0700(self):
        home_sub = self.root / "home-private"
        home_sub.mkdir(mode=0o700)
        target = home_sub / ".cache" / "covey"
        target.mkdir(parents=True)
        os.chmod(target, 0o755)
        local_paths.ensure_private_dir(target, allow_unsticky_parent=False, probe_write=True)
        self.assertEqual(stat.S_IMODE(os.lstat(target).st_mode), 0o700)


class ResolveRootsLinuxAndDarwinTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_linux_prefers_clean_xdg_ignores_task_xdg_and_skips_nfs_symlink_cache(self):
        home = self.root / "home"
        home.mkdir(mode=0o700)
        net = self.root / "nfs"
        (home / ".cache").symlink_to(net / "cache")
        clean_state = self.root / "xdg-state"
        clean_state.mkdir(mode=0o700)
        task_dir = self.root / "runs" / "turn-1"
        task_cache = task_dir / "cache"
        task_cache.mkdir(parents=True)
        fake_var_tmp = self.root / "var-tmp"
        fake_var_tmp.mkdir(mode=0o700)
        os.chmod(fake_var_tmp, 0o1777)

        mountinfo = self.root / "mountinfo"
        mountinfo.write_text(
            f"1 1 0:1 / / rw - ext4 /dev/sda1 rw\n2 1 0:2 / {net} rw - nfs4 server:/ rw\n",
            encoding="utf-8",
        )
        uid = os.getuid()
        var_cache = fake_var_tmp / f"covey-cache-u{uid}"

        orig_linux_candidates = local_paths._linux_candidates

        def patched_candidates(kind, env, resolved_home, cur_uid):
            items = orig_linux_candidates(kind, env, resolved_home, cur_uid)
            remapped = []
            for item in items:
                if item.path.parent == Path("/var/tmp"):
                    remapped.append(local_paths._Candidate(
                        fake_var_tmp / item.path.name,
                        item.allow_unsticky_parent,
                        item.min_bytes,
                        item.allow_memory,
                        item.warning,
                    ))
                else:
                    remapped.append(item)
            return remapped

        env = {
            "HOME": str(home),
            "XDG_STATE_HOME": str(clean_state),
            "XDG_CACHE_HOME": str(task_cache),
            "COVEY_TASK_DIR": str(task_dir),
        }
        with mock.patch("covey.core.local_paths._linux_candidates", side_effect=patched_candidates):
            roots = local_paths.resolve_local_roots(environ=env, mountinfo=mountinfo, platform="linux", probe_write=True)

        self.assertEqual(roots.state_root, clean_state / "covey")
        self.assertEqual(roots.db_root, clean_state / "covey" / "state")
        self.assertEqual(roots.logs_root, clean_state / "covey" / "logs")
        # Task XDG_CACHE_HOME was ignored and ~/.cache -> NFS was rejected, so cache fell back to /var/tmp.
        self.assertEqual(roots.cache_root, var_cache)
        self.assertEqual(roots.warnings, ())

    def test_linux_fallback_order_var_tmp_before_tmp_probe_failure_and_tmpfs_warning(self):
        uid = os.getuid()
        var_dir = self.root / "var-tmp"
        tmp_dir = self.root / "plain-tmp"
        var_dir.mkdir()
        tmp_dir.mkdir()
        os.chmod(var_dir, 0o1777)
        os.chmod(tmp_dir, 0o777)
        var_state = var_dir / f"covey-state-u{uid}"
        tmp_state = tmp_dir / f"covey-state-u{uid}"

        candidates = [
            local_paths._Candidate(self.root / "net-home" / ".local/state/covey"),
            local_paths._Candidate(var_state, min_bytes=local_paths.MIN_FALLBACK_BYTES),
            local_paths._Candidate(tmp_state, allow_unsticky_parent=True),
            local_paths._Candidate(var_state, min_bytes=0),
            local_paths._Candidate(tmp_state, allow_unsticky_parent=True, allow_memory=True, warning=local_paths.WARN_TMPFS_FALLBACK),
        ]

        # Case 1: /var/tmp healthy >= 1 GiB -> /var/tmp wins over /tmp.
        def fake_inspect_var_ok(path, mountinfo=None):
            text = str(path)
            if "net-home" in text:
                return _fs_info(text, tier="network", fstype="nfs4")
            return _fs_info(text, tier="local", avail_bytes=5 << 30)

        with mock.patch("covey.state.fs.inspect", side_effect=fake_inspect_var_ok):
            chosen, _, warn = local_paths._select_candidate(candidates, None, probe_write=True, require_exec=False)
        self.assertEqual((chosen, warn), (var_state, ""))

        # Case 2: probe write on /var/tmp hits EDQUOT -> falls back to unsticky /tmp; when /tmp is tmpfs, emits warning.
        def fake_inspect_tmpfs(path, mountinfo=None):
            text = str(path)
            if "net-home" in text:
                return _fs_info(text, tier="network", fstype="nfs4")
            if str(tmp_dir) in text:
                return _fs_info(text, tier="memory", fstype="tmpfs", avail_bytes=2 << 30)
            return _fs_info(text, tier="local", avail_bytes=5 << 30)

        real_probe = local_paths._probe_dir_write
        probe_calls = {"n": 0}

        def failing_var_probe(dir_fd):
            probe_calls["n"] += 1
            if probe_calls["n"] <= 2:
                raise OSError(errno.EDQUOT, "Disk quota exceeded")
            real_probe(dir_fd)

        with (
            mock.patch("covey.state.fs.inspect", side_effect=fake_inspect_tmpfs),
            mock.patch("covey.core.local_paths._probe_dir_write", side_effect=failing_var_probe),
            self.assertLogs("covey.core.local_paths", level="WARNING"),
        ):
            chosen2, info2, warn2 = local_paths._select_candidate(candidates, None, probe_write=True, require_exec=False)
        self.assertEqual(chosen2, tmp_state)
        self.assertEqual(info2.tier, "memory")
        self.assertEqual(warn2, local_paths.WARN_TMPFS_FALLBACK)

    def test_darwin_layout_and_roaming_smb_home_fallback(self):
        mac_home = self.root / "Users" / "alice"
        mac_home.mkdir(parents=True)
        mac_sandbox = mac_home / "covey-data" / "tmp" / "agy-home-feedface"
        mac_sandbox.mkdir(parents=True)
        (mac_sandbox / ".zshrc").symlink_to(mac_home / ".zshrc")
        (mac_home / ".zshrc").write_text("# z\n", encoding="utf-8")

        with mock.patch("covey.state.fs.inspect", side_effect=lambda p, mountinfo=None: _fs_info(p, fstype="apfs")):
            roots = local_paths.resolve_local_roots(
                environ={"HOME": str(mac_sandbox)},
                platform="darwin",
                probe_write=True,
            )
        self.assertEqual(roots.state_root, mac_home / "Library" / "Application Support" / "Covey")
        self.assertEqual(roots.db_root, mac_home / "Library" / "Application Support" / "Covey" / "state")
        self.assertEqual(roots.logs_root, mac_home / "Library" / "Logs" / "Covey")
        self.assertEqual(roots.cache_root, mac_home / "Library" / "Caches" / "Covey")

        # Roaming SMB home: cache falls back to CS_DARWIN_USER_CACHE_DIR, state/logs fall back to /private/var/tmp.
        smb_home = self.root / "Volumes" / "smb-home"
        darwin_cache = self.root / "darwin-user-cache"
        darwin_cache.mkdir()
        fake_private_var_tmp = self.root / "private-var-tmp"
        fake_private_var_tmp.mkdir()

        def fake_inspect_smb(path, mountinfo=None):
            text = str(path)
            if str(smb_home) in text:
                return _fs_info(text, tier="network", fstype="smbfs")
            return _fs_info(text, tier="local", fstype="apfs", avail_bytes=10 << 30)

        orig_darwin = local_paths._darwin_candidates

        def patched_darwin(kind, home, uid):
            return [
                local_paths._Candidate(
                    fake_private_var_tmp / c.path.name if str(c.path).startswith("/private/var/tmp/") else c.path,
                    c.allow_unsticky_parent,
                    c.min_bytes,
                    c.allow_memory,
                    c.warning,
                )
                for c in orig_darwin(kind, home, uid)
            ]

        with (
            mock.patch("covey.state.fs.inspect", side_effect=fake_inspect_smb),
            mock.patch("covey.core.local_paths.pwd.getpwuid", return_value=mock.Mock(pw_dir=str(smb_home))),
            mock.patch("covey.core.local_paths._darwin_user_cache_dir", return_value=darwin_cache / "covey"),
            mock.patch("covey.core.local_paths._darwin_candidates", side_effect=patched_darwin),
        ):
            roots2 = local_paths.resolve_local_roots(environ={"HOME": str(smb_home)}, platform="darwin", probe_write=True)
        uid = os.getuid()
        self.assertEqual(roots2.cache_root, darwin_cache / "covey")
        self.assertEqual(roots2.logs_root, fake_private_var_tmp / f"covey-logs-u{uid}")
        self.assertEqual(roots2.state_root, fake_private_var_tmp / f"covey-state-u{uid}")

    def test_derived_paths_tmpdir_noexec_and_existing_log_fallback(self):
        base = self.root / "local"
        roots = local_paths.LocalRoots(
            state_root=base / "state-root",
            db_root=base / "state-root" / "state",
            logs_root=base / "state-root" / "logs",
            cache_root=base / "cache-root",
            warnings=(),
            state_fs=_fs_info(base / "state-root"),
            logs_fs=_fs_info(base / "state-root" / "logs"),
            cache_fs=_fs_info(base / "cache-root"),
        )
        state_dir = self.root / "state-inst"
        data_dir = self.root / "data-home"
        skey = local_paths.service_key(state_dir)
        dkey = local_paths.data_key(data_dir)
        self.assertEqual(len(skey), 24)
        self.assertEqual(len(dkey), 16)

        # state_db_dir stays in-place on local disk, moves to db_root/<key> on network disk.
        with mock.patch("covey.state.fs.inspect", return_value=_fs_info(state_dir, tier="local")):
            self.assertEqual(local_paths.state_db_dir(state_dir, roots=roots), state_dir / "state")
        with mock.patch("covey.state.fs.inspect", return_value=_fs_info(state_dir, tier="network", fstype="nfs4")):
            self.assertEqual(local_paths.state_db_dir(state_dir, roots=roots), roots.db_root / skey)

        self.assertEqual(local_paths.bridge_log(state_dir, roots=roots), roots.logs_root / skey / "bridge.log")
        self.assertEqual(local_paths.state_log(state_dir, roots=roots), roots.logs_root / skey / "state.log")
        self.assertEqual(local_paths.service_logs_dir(data_dir, roots=roots), roots.logs_root / f"service-{dkey}")
        self.assertEqual(local_paths.manager_log(data_dir, roots=roots), roots.logs_root / f"service-{dkey}" / "manager.log")
        self.assertEqual(local_paths.plugin_log_file(data_dir, "demo", roots=roots), roots.logs_root / f"plugins-{dkey}" / "demo.log")
        self.assertEqual(local_paths.plugin_log_dir(data_dir, "demo", roots=roots), roots.logs_root / f"plugins-{dkey}" / "demo")
        self.assertEqual(local_paths.plugin_cache_dir(data_dir, "demo", roots=roots), roots.cache_root / f"plugins-{dkey}" / "demo")
        demo_tag = hashlib.sha256(f"{local_paths.safe_resolve_path(data_dir)}\0demo".encode("utf-8")).hexdigest()[:8]
        demo_tmp = local_paths.plugin_tmp_dir(data_dir, "demo", roots=roots)
        self.assertEqual(demo_tmp.name, demo_tag)
        self.assertLessEqual(len(os.fsencode(str(demo_tmp))), local_paths.PLUGIN_TMP_MAX_BYTES)
        short_roots = local_paths.LocalRoots(
            state_root=Path("/home/tiger/.local/state/covey"),
            db_root=Path("/home/tiger/.local/state/covey/state"),
            logs_root=Path("/home/tiger/.local/state/covey/logs"),
            cache_root=Path("/home/tiger/.cache/covey"),
            warnings=(),
            state_fs=roots.state_fs,
            logs_fs=roots.logs_fs,
            cache_fs=roots.cache_fs,
        )
        self.assertEqual(local_paths.plugin_tmp_dir(data_dir, "demo", roots=short_roots), short_roots.cache_root / "t" / demo_tag)
        self.assertEqual(local_paths.core_cache_dir(data_dir, "turn-index", roots=roots), roots.cache_root / f"core-{dkey}" / "turn-index")
        self.assertEqual(local_paths.browser_runtime_root(data_dir, roots=roots), roots.cache_root / f"browser-{dkey}")

        # Explicit COVEY_TMPDIR wins for runtime_tmp and deploy_tmp.
        explicit = self.root / "my-tmp"
        self.assertEqual(local_paths.runtime_tmp(state_dir, {"COVEY_TMPDIR": str(explicit)}, roots=roots), explicit.resolve())
        self.assertEqual(local_paths.runtime_tmp(state_dir, {}, roots=roots), roots.cache_root / "tmp" / skey)
        self.assertEqual(local_paths.deploy_tmp(data_dir, "20261220", {"COVEY_TMPDIR": str(explicit)}, roots=roots), explicit.resolve() / "20261220")
        self.assertEqual(local_paths.deploy_tmp(data_dir, "20261220", {}, roots=roots), roots.cache_root / "deploy-tmp" / dkey / "20261220")

        # When default cache_root is noexec, deploy_tmp re-resolves with require_exec=True.
        noexec_roots = local_paths.LocalRoots(
            state_root=roots.state_root,
            db_root=roots.db_root,
            logs_root=roots.logs_root,
            cache_root=roots.cache_root,
            warnings=(),
            state_fs=roots.state_fs,
            logs_fs=roots.logs_fs,
            cache_fs=_fs_info(roots.cache_root, noexec=True),
        )
        exec_roots = local_paths.LocalRoots(
            state_root=roots.state_root,
            db_root=roots.db_root,
            logs_root=roots.logs_root,
            cache_root=base / "exec-cache",
            warnings=(),
            state_fs=roots.state_fs,
            logs_fs=roots.logs_fs,
            cache_fs=_fs_info(base / "exec-cache", noexec=False),
        )
        with mock.patch("covey.core.local_paths.resolve_local_roots", return_value=exec_roots) as mocked_resolve:
            got_deploy = local_paths.deploy_tmp(data_dir, "run1", {}, roots=noexec_roots)
        mocked_resolve.assert_called_once_with(environ={}, probe_write=False, require_exec=True)
        self.assertEqual(got_deploy, base / "exec-cache" / "deploy-tmp" / dkey / "run1")

        # Path traversal guard on names.
        for bad in ("", ".", "..", "../escape", "a/b"):
            with self.assertRaises(ValueError):
                local_paths.plugin_cache_dir(data_dir, bad, roots=roots)
            with self.assertRaises(ValueError):
                local_paths.plugin_log_file(data_dir, bad, roots=roots)
            with self.assertRaises(ValueError):
                local_paths.plugin_tmp_dir(data_dir, bad, roots=roots)

        # macOS 29-character username: browser_runtime_root + /login/login.sock must stay within 104B AF_UNIX limit.
        mac_home = Path("/Users") / ("u" * 29)
        with mock.patch("covey.state.fs.inspect", side_effect=lambda p, mountinfo=None: _fs_info(p, fstype="apfs")):
            mac_roots = local_paths.resolve_local_roots(
                environ={"HOME": str(mac_home)},
                platform="darwin",
                probe_write=False,
            )
        mac_sock = local_paths.browser_runtime_root(data_dir, roots=mac_roots) / "login" / "login.sock"
        self.assertEqual(mac_sock, mac_home / "Library" / "Caches" / "Covey" / f"browser-{dkey}" / "login" / "login.sock")
        sock_bytes = len(os.fsencode(str(mac_sock)))
        self.assertLessEqual(sock_bytes, 104)
        self.assertLessEqual(sock_bytes + 1, 104)

        # resolve_existing_log prefers new path, falls back to legacy when only legacy exists.
        new_log = self.root / "new.log"
        old_log = self.root / "old.log"
        self.assertEqual(local_paths.resolve_existing_log(new_log, old_log), new_log)
        old_log.write_text("legacy\n", encoding="utf-8")
        self.assertEqual(local_paths.resolve_existing_log(new_log, old_log), old_log)
        new_log.write_text("fresh\n", encoding="utf-8")
        self.assertEqual(local_paths.resolve_existing_log(new_log, old_log), new_log)

    def test_plugin_tmp_dir_short_budget_isolation_fallback_and_nofollow_guard(self):
        uid = os.getuid()
        data_a = self.root / "data-a"
        data_b = self.root / "data-b"
        max_pid = "a" * 32
        long_pid = "linux-intranet-browser-123456789"

        # 1) Normal Linux home + 32-char plugin ID stays under <cache_root>/t/<8-hex> and <= 58 bytes.
        normal_home = Path("/home/tiger")
        with mock.patch("covey.state.fs.inspect", side_effect=lambda p, mountinfo=None: _fs_info(p)):
            normal_roots = local_paths.resolve_local_roots(
                environ={"HOME": str(normal_home)}, platform="linux", probe_write=False
            )
            p_max = local_paths.plugin_tmp_dir(data_a, max_pid, roots=normal_roots, platform="linux")
            p_long = local_paths.plugin_tmp_dir(data_a, long_pid, roots=normal_roots, platform="linux")
            p_other_data = local_paths.plugin_tmp_dir(data_b, max_pid, roots=normal_roots, platform="linux")
        self.assertEqual(p_max.parent, normal_home / ".cache" / "covey" / "t")
        self.assertEqual(len(p_max.name), 8)
        self.assertLessEqual(len(os.fsencode(str(p_max))), local_paths.PLUGIN_TMP_MAX_BYTES)
        self.assertLessEqual(len(os.fsencode(str(p_long))), local_paths.PLUGIN_TMP_MAX_BYTES)
        self.assertNotEqual(p_max, p_long)
        self.assertNotEqual(p_max, p_other_data)

        # 2) Very long Linux home (>58 bytes under cache_root) falls back to /var/tmp/covey-t-u<uid>/<8-hex>,
        #    and falls back further to /tmp/covey-t-u<uid>/<8-hex> when /var/tmp is unavailable.
        long_home = Path("/home") / ("very_long_corporate_username_" + "x" * 20)
        with mock.patch("covey.state.fs.inspect", side_effect=lambda p, mountinfo=None: _fs_info(p)):
            long_roots = local_paths.resolve_local_roots(
                environ={"HOME": str(long_home)}, platform="linux", probe_write=False
            )
            fb_var = local_paths.plugin_tmp_dir(data_a, max_pid, roots=long_roots, platform="linux")
        self.assertEqual(fb_var.parent, Path(f"/var/tmp/covey-t-u{uid}"))
        self.assertEqual(fb_var.name, p_max.name)
        self.assertLessEqual(len(os.fsencode(str(fb_var))), local_paths.PLUGIN_TMP_MAX_BYTES)

        def inspect_var_readonly(path, mountinfo=None):
            text = str(path)
            if text.startswith("/var/tmp"):
                return _fs_info(text, writable=False, readonly=True)
            return _fs_info(text, tier="memory", fstype="tmpfs")

        with mock.patch("covey.state.fs.inspect", side_effect=inspect_var_readonly):
            fb_tmp = local_paths.plugin_tmp_dir(data_a, max_pid, roots=long_roots, platform="linux")
        self.assertEqual(fb_tmp.parent, Path(f"/tmp/covey-t-u{uid}"))
        self.assertEqual(fb_tmp.name, p_max.name)
        self.assertLessEqual(len(os.fsencode(str(fb_tmp))), local_paths.PLUGIN_TMP_MAX_BYTES)

        # 3) macOS 29-char username also stays <= 58 bytes via /private/var/tmp fallback.
        mac_home = Path("/Users") / ("u" * 29)
        with mock.patch("covey.state.fs.inspect", side_effect=lambda p, mountinfo=None: _fs_info(p, fstype="apfs")):
            mac_roots = local_paths.resolve_local_roots(
                environ={"HOME": str(mac_home)}, platform="darwin", probe_write=False
            )
            fb_mac = local_paths.plugin_tmp_dir(data_a, max_pid, roots=mac_roots, platform="darwin")
        self.assertEqual(fb_mac.parent, Path(f"/private/var/tmp/covey-t-u{uid}"))
        self.assertLessEqual(len(os.fsencode(str(fb_mac))), local_paths.PLUGIN_TMP_MAX_BYTES)

        # 4) prepare_plugin_tmp_dir enforces 0700, owner match and O_NOFOLLOW on both bucket and leaf.
        shared = self.root / "shared-tmp"
        shared.mkdir()
        os.chmod(shared, 0o1777)
        valid_leaf = shared / f"covey-t-u{uid}" / "deadbeef"
        local_paths.prepare_plugin_tmp_dir(valid_leaf, probe_write=True)
        self.assertEqual(stat.S_IMODE(os.lstat(valid_leaf.parent).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.lstat(valid_leaf).st_mode), 0o700)

        victim = self.root / "victim"
        victim.mkdir(mode=0o700)
        sym_bucket = shared / f"covey-t-u{uid + 1}"
        sym_bucket.symlink_to(victim)
        with self.assertRaises(OSError):
            local_paths.prepare_plugin_tmp_dir(sym_bucket / "11223344", probe_write=True)
        self.assertEqual(list(victim.iterdir()), [])

        sym_leaf = valid_leaf.parent / "cafebabe"
        sym_leaf.symlink_to(victim)
        with self.assertRaises(OSError):
            local_paths.prepare_plugin_tmp_dir(sym_leaf, probe_write=True)
        self.assertEqual(list(victim.iterdir()), [])

        wide_bucket = shared / f"covey-t-u{uid + 2}"
        wide_bucket.mkdir()
        os.chmod(wide_bucket, 0o755)
        with self.assertRaises(ValueError):
            local_paths.prepare_plugin_tmp_dir(wide_bucket / "55667788", probe_write=False)

        with mock.patch("covey.core.local_paths.os.geteuid", return_value=uid + 99999):
            with self.assertRaises(ValueError):
                local_paths.prepare_plugin_tmp_dir(valid_leaf, probe_write=False)

    def test_low_space_var_tmp_prefers_local_disk_over_tmpfs_and_all_failed_raises(self):
        var_state = self.root / "var-low"
        tmp_state = self.root / "tmp-mem"
        candidates = [
            local_paths._Candidate(var_state, min_bytes=local_paths.MIN_FALLBACK_BYTES),
            local_paths._Candidate(tmp_state, allow_unsticky_parent=True),
            local_paths._Candidate(var_state, min_bytes=0),
            local_paths._Candidate(tmp_state, allow_unsticky_parent=True, allow_memory=True, warning=local_paths.WARN_TMPFS_FALLBACK),
        ]

        def inspect_low_var_tmpfs(path, mountinfo=None):
            if str(path) == str(var_state):
                return _fs_info(path, tier="local", avail_bytes=200 << 20)
            return _fs_info(path, tier="memory", fstype="tmpfs", avail_bytes=4 << 30)

        # Prefer local /var/tmp even below 1 GiB over tmpfs /tmp, and probe_write=False never creates dirs.
        with mock.patch("covey.state.fs.inspect", side_effect=inspect_low_var_tmpfs):
            chosen, _, warn = local_paths._select_candidate(candidates, None, probe_write=False, require_exec=False)
        self.assertEqual((chosen, warn), (var_state, ""))
        self.assertFalse(var_state.exists())

        # If every candidate is network/readonly, raise OSError rather than returning network storage.
        with mock.patch("covey.state.fs.inspect", side_effect=lambda p, mountinfo=None: _fs_info(p, tier="network", fstype="nfs4")):
            with self.assertRaises(OSError):
                local_paths._select_candidate(candidates, None, probe_write=False, require_exec=False)

    def test_service_key_and_data_key_match_process_hash_without_touching_hung_nfs(self):
        real_state = self.root / "local-state"
        real_state.mkdir()
        link_state = self.root / "link-state"
        link_state.symlink_to(real_state)
        net_mount = self.root / "sim-nfs"
        net_state = net_mount / "harness-demo"
        net_state.mkdir(parents=True)

        mountinfo = self.root / "mountinfo"
        mountinfo.write_text(
            f"1 1 0:1 / / rw - ext4 /dev/sda1 rw\n"
            f"2 1 0:2 / {net_mount} rw - nfs4 server:/ rw\n"
            f"3 1 0:3 / /hung-nfs rw - nfs4 hung.invalid:/ rw\n",
            encoding="utf-8",
        )

        # Hash parity with core/process.py and state/place.py for local, symlinked-local and canonical NFS paths.
        for sample in (real_state, link_state, net_state):
            self.assertEqual(
                local_paths.service_key(sample, mountinfo=mountinfo),
                process.service_key(sample, mountinfo=mountinfo),
            )
            self.assertEqual(local_paths.service_key(sample, mountinfo=mountinfo), place.service_key(sample))
            expected_data_key = hashlib.sha256(str(sample.resolve()).encode()).hexdigest()[:16]
            self.assertEqual(local_paths.data_key(sample, mountinfo=mountinfo), expected_data_key)

        # Local symlink pointing onto a hung NFS mount must resolve the local link without any lstat/readlink on /hung-nfs.
        local_to_hung = self.root / "to-hung"
        local_to_hung.symlink_to("/hung-nfs/team/state")
        real_lstat = os.lstat
        real_readlink = os.readlink

        def guard_lstat(path, *args, **kwargs):
            text = os.fspath(path)
            if text == "/hung-nfs" or text.startswith("/hung-nfs/"):
                raise AssertionError(f"lstat touched hung network mount: {text}")
            return real_lstat(path, *args, **kwargs)

        def guard_readlink(path, *args, **kwargs):
            text = os.fspath(path)
            if text == "/hung-nfs" or text.startswith("/hung-nfs/"):
                raise AssertionError(f"readlink touched hung network mount: {text}")
            return real_readlink(path, *args, **kwargs)

        with (
            mock.patch("covey.state.fs.os.lstat", side_effect=guard_lstat),
            mock.patch("covey.state.fs.os.readlink", side_effect=guard_readlink),
        ):
            self.assertEqual(
                local_paths.service_key("/hung-nfs/team/state", mountinfo=mountinfo),
                hashlib.sha256(b"/hung-nfs/team/state").hexdigest()[:24],  # taste: ignore[TASTE017]
            )
            self.assertEqual(
                local_paths.service_key(local_to_hung, mountinfo=mountinfo),
                hashlib.sha256(b"/hung-nfs/team/state").hexdigest()[:24],  # taste: ignore[TASTE017]
            )
            self.assertEqual(
                local_paths.data_key("/hung-nfs/team/data", mountinfo=mountinfo),
                hashlib.sha256(b"/hung-nfs/team/data").hexdigest()[:16],
            )

    def test_query_helpers_default_probe_write_false_perform_zero_disk_writes(self):
        fake_home = self.root / "uncreated-home"
        xdg_state = self.root / "uncreated-xdg-state"
        xdg_cache = self.root / "uncreated-xdg-cache"
        state_dir = self.root / "inst-state"
        data_dir = self.root / "inst-data"
        net_state = self.root / "nfs" / "inst-state"

        mountinfo = self.root / "mountinfo"
        mountinfo.write_text(
            f"1 1 0:1 / / rw - ext4 /dev/sda1 rw\n"
            f"2 1 0:2 / {self.root / 'nfs'} rw - nfs4 server:/ rw\n",
            encoding="utf-8",
        )
        env = {
            "HOME": str(fake_home),
            "XDG_STATE_HOME": str(xdg_state),
            "XDG_CACHE_HOME": str(xdg_cache),
        }
        skey = local_paths.service_key(state_dir, mountinfo=mountinfo)
        net_skey = local_paths.service_key(net_state, mountinfo=mountinfo)
        dkey = local_paths.data_key(data_dir, mountinfo=mountinfo)
        expected_logs = xdg_state / "covey" / "logs"
        expected_db = xdg_state / "covey" / "state"
        expected_cache = xdg_cache / "covey"

        def fail_write(*args, **kwargs):
            raise OSError(errno.EDQUOT, "Disk quota exceeded")

        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("covey.state.fs.MOUNTINFO_PATH", str(mountinfo)),
            mock.patch("covey.core.local_paths.os.mkdir", side_effect=fail_write),
            mock.patch("covey.core.local_paths.os.open", side_effect=fail_write),
            mock.patch("covey.core.local_paths.ensure_private_dir", side_effect=AssertionError("must not probe write")),
        ):
            roots = local_paths.resolve_local_roots(mountinfo=mountinfo)
            self.assertEqual(roots.state_root, xdg_state / "covey")
            self.assertEqual(roots.cache_root, expected_cache)
            self.assertEqual(local_paths.state_db_dir(net_state, mountinfo=mountinfo), expected_db / net_skey)
            self.assertEqual(local_paths.bridge_logs_dir(state_dir), expected_logs / skey)
            self.assertEqual(local_paths.bridge_log(state_dir), expected_logs / skey / "bridge.log")
            self.assertEqual(local_paths.state_log(state_dir), expected_logs / skey / "state.log")
            self.assertEqual(local_paths.service_logs_dir(data_dir), expected_logs / f"service-{dkey}")
            self.assertEqual(local_paths.manager_log(data_dir), expected_logs / f"service-{dkey}" / "manager.log")
            self.assertEqual(local_paths.plugin_logs_root(data_dir), expected_logs / f"plugins-{dkey}")
            self.assertEqual(local_paths.plugin_log_file(data_dir, "demo"), expected_logs / f"plugins-{dkey}" / "demo.log")
            self.assertEqual(local_paths.plugin_log_dir(data_dir, "demo"), expected_logs / f"plugins-{dkey}" / "demo")
            self.assertEqual(local_paths.plugin_cache_dir(data_dir, "demo"), expected_cache / f"plugins-{dkey}" / "demo")
            demo_tag = hashlib.sha256(f"{local_paths.safe_resolve_path(data_dir, mountinfo=mountinfo)}\0demo".encode("utf-8")).hexdigest()[:8]
            demo_tmp = local_paths.plugin_tmp_dir(data_dir, "demo")
            self.assertEqual(demo_tmp.name, demo_tag)
            self.assertLessEqual(len(os.fsencode(str(demo_tmp))), local_paths.PLUGIN_TMP_MAX_BYTES)
            self.assertEqual(local_paths.core_cache_dir(data_dir, "turn-index"), expected_cache / f"core-{dkey}" / "turn-index")
            self.assertEqual(local_paths.browser_runtime_root(data_dir), expected_cache / f"browser-{dkey}")
            self.assertEqual(local_paths.runtime_tmp(state_dir), expected_cache / "tmp" / skey)
            self.assertEqual(local_paths.deploy_tmp(data_dir), expected_cache / "deploy-tmp" / dkey)
            self.assertEqual(local_paths.deploy_tmp(data_dir, "20261220"), expected_cache / "deploy-tmp" / dkey / "20261220")

        # Zero filesystem side effects from any default read-only call.
        self.assertFalse(xdg_state.exists())
        self.assertFalse(xdg_cache.exists())
        self.assertFalse(fake_home.exists())

        # Explicit probe_write=True creates 0700 roots and cleans up probe files.
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("covey.state.fs.MOUNTINFO_PATH", str(mountinfo)),
        ):
            self.assertEqual(local_paths.bridge_log(state_dir, probe_write=True), expected_logs / skey / "bridge.log")
            self.assertEqual(local_paths.deploy_tmp(data_dir, "20261220", probe_write=True), expected_cache / "deploy-tmp" / dkey / "20261220")
        self.assertEqual(stat.S_IMODE(os.lstat(xdg_state / "covey").st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.lstat(expected_cache).st_mode), 0o700)
        self.assertEqual(list((xdg_state / "covey").iterdir()), [])
        self.assertEqual(list(expected_cache.iterdir()), [])


class LocalPathsCliTest(unittest.TestCase):
    def setUp(self):
        # Place the CLI fixture on a real local executable filesystem when available, so tests stay isolated
        # even when TMPDIR points at NFS or /dev/shm (tmpfs/noexec).
        local_parent: str | None = None
        for candidate in (tempfile.gettempdir(), "/var/tmp", "/tmp"):
            info = fs.inspect(candidate)
            if info.tier == "local" and info.writable and not info.readonly and not info.noexec:
                local_parent = candidate
                break
        temp = tempfile.TemporaryDirectory(dir=local_parent, prefix="covey-local-paths-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.has_local_root = local_parent is not None

    def test_cli_five_subcommands_output_paths_without_writing_disk(self):
        fake_home = self.root / "cli-home"
        xdg_state = self.root / "cli-xdg-state"
        xdg_cache = self.root / "cli-xdg-cache"
        state_dir = self.root / "cli-state"
        data_dir = self.root / "cli-data"

        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(fake_home),
            "XDG_STATE_HOME": str(xdg_state),
            "XDG_CACHE_HOME": str(xdg_cache),
        }
        skey = local_paths.service_key(state_dir)
        dkey = local_paths.data_key(data_dir)
        if self.has_local_root:
            expected_state_logs = xdg_state / "covey" / "logs"
            expected_cache = xdg_cache / "covey"
        else:
            fallback_roots = local_paths.resolve_local_roots(environ=env, probe_write=False, require_exec=True)
            expected_state_logs = fallback_roots.logs_root
            expected_cache = fallback_roots.cache_root
        expected_cases = [
            (["bridge-log", str(state_dir)], expected_state_logs / skey / "bridge.log"),
            (["state-log", str(state_dir)], expected_state_logs / skey / "state.log"),
            (["manager-log", str(data_dir)], expected_state_logs / f"service-{dkey}" / "manager.log"),
            (["deploy-tmp", str(data_dir)], expected_cache / "deploy-tmp" / dkey),
            (["deploy-tmp", str(data_dir), "20261220"], expected_cache / "deploy-tmp" / dkey / "20261220"),
            (["browser-runtime", str(data_dir)], expected_cache / f"browser-{dkey}"),
        ]

        for argv, expected in expected_cases:
            with self.subTest(argv=argv):
                done = subprocess.run(
                    [sys.executable, "-B", "-m", "covey.core.local_paths", *argv],
                    cwd=REPO,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, msg=done.stderr)
                self.assertEqual(done.stderr, "")
                self.assertEqual(done.stdout.splitlines(), [str(expected)])

        # CLI queries must stay strictly read-only and create no directories.
        self.assertFalse(xdg_state.exists())
        self.assertFalse(xdg_cache.exists())
        self.assertFalse(fake_home.exists())

    def test_cli_rejects_invalid_arguments_and_reports_errors(self):
        data_dir = self.root / "cli-data"
        bad_cmd = subprocess.run(
            [sys.executable, "-B", "-m", "covey.core.local_paths", "unknown-cmd", str(data_dir)],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(bad_cmd.returncode, 0)
        self.assertEqual(bad_cmd.stdout, "")
        self.assertTrue(bad_cmd.stderr.strip())

        bad_stamp = subprocess.run(
            [sys.executable, "-B", "-m", "covey.core.local_paths", "deploy-tmp", str(data_dir), "../escape"],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_stamp.returncode, 2)
        self.assertEqual(bad_stamp.stdout, "")
        self.assertIn("stamp", bad_stamp.stderr)

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch("covey.core.local_paths.resolve_local_roots", side_effect=OSError("no writable local directory")),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = local_paths.main(["bridge-log", str(data_dir)])
        self.assertEqual(rc, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("no writable local directory", err.getvalue())

    def test_ensure_private_dir_and_core_mkdir_never_poison_shared_parent_under_umask_0022(self):
        import stat
        from covey.core import logs, process, state
        from covey.service import install

        shared_tmp = self.root / "shared-var-tmp"
        shared_tmp.mkdir(mode=0o777)
        os.chmod(shared_tmp, 0o1777)
        old_umask = os.umask(0o022)
        self.addCleanup(os.umask, old_umask)

        # 1) local_paths.ensure_private_dir creates every missing ancestor strictly 0o700 under sticky parent.
        nested = shared_tmp / "covey-cache-u1" / "plugins-x" / "demo" / "tmp"
        local_paths.ensure_private_dir(nested, probe_write=False)
        for level in (shared_tmp / "covey-cache-u1", shared_tmp / "covey-cache-u1" / "plugins-x", nested.parent, nested):
            self.assertEqual(stat.S_IMODE(level.stat().st_mode), 0o700, f"{level} poisoned under umask 0022")
        # Subsequent strict probe on the top root under shared parent must pass (not raise ValueError 0o755).
        local_paths.ensure_private_dir(shared_tmp / "covey-cache-u1", probe_write=True)

        # 2) state.ensure_private_dir, process.open_log_fd, and logs.line_log also create 0o700 ancestors.
        state_nested = shared_tmp / "covey-state-u2" / "logs" / "sub"
        state.ensure_private_dir(state_nested)
        local_paths.ensure_private_dir(shared_tmp / "covey-state-u2", probe_write=True)

        log_path = shared_tmp / "covey-state-u3" / "logs" / "a.log"
        with process.open_log_fd(log_path) as fd:
            self.assertIsInstance(fd, int)
        local_paths.ensure_private_dir(shared_tmp / "covey-state-u3", probe_write=True)

        line_path = shared_tmp / "covey-state-u4" / "logs" / "b.log"
        logs.line_log(line_path, max_bytes=1024)("hello")
        local_paths.ensure_private_dir(shared_tmp / "covey-state-u4", probe_write=True)

        # 3) prepared_deploy_tmpdir creates 0o700, degrades on error, and cleans up freshly created dir + empty parent.
        data = self.root / "deploy-data"
        data.mkdir()
        fallback = self.root / "deploy-fallback"
        with local_paths.prepared_deploy_tmpdir(data, "stamp-1", fallback=fallback) as td:
            self.assertTrue(td.is_dir())
            self.assertEqual(stat.S_IMODE(td.stat().st_mode), 0o700)
            created_path = td
        self.assertFalse(created_path.exists(), "prepared_deploy_tmpdir must clean up freshly created dir")
        self.assertFalse(created_path.parent.exists(), "prepared_deploy_tmpdir must prune empty data_key parent")

        with mock.patch.object(local_paths, "deploy_tmp", side_effect=OSError("disk full")):
            with local_paths.prepared_deploy_tmpdir(data, "stamp-2", fallback=fallback) as fb:
                self.assertEqual(fb, fallback)
                self.assertTrue(fallback.is_dir())

        # 4) cron_line sets umask 077 before mkdir -p.
        self.assertIn("umask 077", install.cron_line(data / "bridge-services"))

        # 5) ensure_bridge_log_symlink preserves second backup instead of deleting and skips directory target.
        st_dir = self.root / "symlink-state"
        st_dir.mkdir()
        loc_log = self.root / "local-bridge.log"
        loc_log.write_text("new\n", encoding="utf-8")
        (st_dir / "bridge.log.pre-m1").write_text("first-old\n", encoding="utf-8")
        (st_dir / "bridge.log").write_text("second-old\n", encoding="utf-8")
        self.assertTrue(local_paths.ensure_bridge_log_symlink(st_dir, loc_log))
        self.assertTrue((st_dir / "bridge.log").is_symlink())
        extra_backups = list(st_dir.glob("bridge.log.pre-m1.*"))
        self.assertEqual(len(extra_backups), 1)
        self.assertEqual(extra_backups[0].read_text(encoding="utf-8"), "second-old\n")

        dir_state = self.root / "symlink-dir-state"
        (dir_state / "bridge.log").mkdir(parents=True)
        self.assertFalse(local_paths.ensure_bridge_log_symlink(dir_state, loc_log))
        self.assertTrue((dir_state / "bridge.log").is_dir())

    def test_process_log_edges_and_remaining_private_dir_callers_under_umask_0022(self):
        import subprocess
        from covey.core import process, state
        from covey.service import memguard

        old_umask = os.umask(0o022)
        self.addCleanup(os.umask, old_umask)

        # open_log_fd and log_to must work on /tmp, existing 0o755 dirs (without chmodding them),
        # and symlinked state dirs, while still creating brand-new nested dirs at 0o700 under shared parents.
        tmp_log = Path("/tmp") / f"covey-r2-p0-1-{os.getpid()}.log"
        self.addCleanup(tmp_log.unlink, missing_ok=True)
        with process.open_log_fd(tmp_log) as fd:
            self.assertNotEqual(fd, subprocess.DEVNULL, "open_log_fd(/tmp/...) must not degrade to DEVNULL")

        shared = self.root / "shared-r2"
        shared.mkdir()
        os.chmod(shared, 0o1777)
        existing_755 = shared / "existing-755"
        existing_755.mkdir()
        os.chmod(existing_755, 0o755)
        with process.open_log_fd(existing_755 / "svc.log") as fd:
            self.assertNotEqual(fd, subprocess.DEVNULL, "open_log_fd under existing 0o755 dir must succeed")
        self.assertEqual(stat.S_IMODE(existing_755.stat().st_mode), 0o755, "open_log_fd must not chmod existing dir")

        real_dir = self.root / "real-log-dir"
        real_dir.mkdir(mode=0o700)
        link_dir = self.root / "link-log-dir"
        os.symlink(real_dir, link_dir)
        with process.open_log_fd(link_dir / "linked.log") as fd:
            self.assertNotEqual(fd, subprocess.DEVNULL, "open_log_fd through symlinked parent must succeed")

        # log_to must not crash with ValueError on existing 0o755 under shared parent (run in child to protect stdio).
        script = (
            "from pathlib import Path; from covey.core import process; "
            f"process.log_to(Path({str(existing_755 / 'log_to.log')!r})); print('r2-log-to-ok')"
        )
        done = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("r2-log-to-ok", (existing_755 / "log_to.log").read_text(encoding="utf-8"))

        # Brand-new nested dir under shared 0o1777 still gets 0o700 at every created segment.
        fresh_log = shared / "fresh-log-root" / "sub" / "a.log"
        with process.open_log_fd(fresh_log) as fd:
            self.assertNotEqual(fd, subprocess.DEVNULL)
        self.assertEqual(stat.S_IMODE((shared / "fresh-log-root").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((shared / "fresh-log-root" / "sub").stat().st_mode), 0o700)

        # state.private_staging and memguard.migrate_legacy_data_dir must never poison shared parent at 0o755.
        staging_root = shared / "covey-staging-r2"
        state.private_staging(staging_root, "nested/uploads")
        local_paths.ensure_private_dir(staging_root, probe_write=True)

        legacy_mg = self.root / "legacy-mg-r2"
        (legacy_mg / "outbox").mkdir(parents=True)
        (legacy_mg / "outbox" / "a.json").write_text('{"ok":1}\n', encoding="utf-8")
        mg_target = shared / "covey-mg-r2" / "service-abc" / "memory-guard"
        memguard.migrate_legacy_data_dir(
            {"data_dir": str(legacy_mg), "data_mount": "/mnt/net"},
            legacy_default=legacy_mg,
            local_default=mg_target,
            is_network=True,
        )
        local_paths.ensure_private_dir(shared / "covey-mg-r2", probe_write=True)

        # Also cover Manager._start and app_setup.follow under shared parent + umask 0022.
        from covey.service import manager as svc_manager
        from covey.app.panels import app_setup

        mgr_root = self.root / "mgr-r2"
        mgr_state = self.root / "mgr-r2-state"
        mgr_root.mkdir()
        mgr_state.mkdir()
        mgr_tmp_target = shared / "covey-mgr-r2" / "tmp" / "svc"
        mgr = svc_manager.Manager(mgr_root)
        manifest = {
            "id": "svc-r2",
            "state_dir": str(mgr_state),
            "workdir": str(self.root),
            "command": [sys.executable, "-c", "pass"],
            "generation": 1,
            "environment": {},
        }
        fake_child = mock.Mock(pid=999999)
        with mock.patch.object(svc_manager, "tmpdir", return_value=mgr_tmp_target), \
                mock.patch.object(svc_manager, "process_identity", return_value=None), \
                mock.patch.object(svc_manager.subprocess, "Popen", return_value=fake_child), \
                mock.patch.object(svc_manager, "say"):
            mgr._start(manifest, "svc-r2", mgr_root / "status.json", {}, 0.0)
        local_paths.ensure_private_dir(shared / "covey-mgr-r2", probe_write=True)

        setup_tmp_target = shared / "covey-appsetup-local" / "tmp" / "svc"
        fake_proc = mock.Mock(stdout=iter([]), poll=lambda: 0, wait=lambda **_kw: 0)
        setup_panel = app_setup.AppSetup.__new__(app_setup.AppSetup)
        setup_panel.runtime = mock.Mock(log=lambda _m: None)
        with mock.patch("covey.core.paths.tmpdir", return_value=setup_tmp_target), \
                mock.patch.object(app_setup.subprocess, "Popen", return_value=fake_proc):
            setup_panel.follow(
                mock.Mock(state_dir=mgr_state), "m1", [sys.executable, "-c", "pass"],
                self.root, {}, {}, mock.Mock(),
            )
        local_paths.ensure_private_dir(shared / "covey-appsetup-local", probe_write=True)

        # install_console_browser.sh cleanup_local_tmp must not rmdir an explicit empty COVEY_TMPDIR.
        explicit_tmp = self.root / "explicit-covey-tmpdir"
        explicit_tmp.mkdir(mode=0o700)
        child_tmp = explicit_tmp / "install-console-browser-999"
        child_tmp.mkdir(mode=0o700)
        install_script = Path(__file__).resolve().parents[1] / "scripts" / "install_console_browser.sh"
        script_text = install_script.read_text(encoding="utf-8")
        fn_start = script_text.index("cleanup_local_tmp() {")
        fn_end = script_text.index("\n}\n", fn_start) + 3
        fn_body = script_text[fn_start:fn_end]
        bash_cmd = f"{fn_body}\nCOVEY_TMPDIR={str(explicit_tmp)!r}\nLOCAL_TMP_DIR={str(child_tmp)!r}\ncleanup_local_tmp\n"
        res = subprocess.run(["bash", "-c", bash_cmd], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(child_tmp.exists())
        self.assertTrue(explicit_tmp.is_dir(), "cleanup_local_tmp must never rmdir explicit COVEY_TMPDIR")


tearDownModule = local_dirs.check


if __name__ == "__main__":
    unittest.main()
