"""Tests for covey/core/local_paths.py: sandbox HOME stripping, XDG filtering, fallback order and macOS layout."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from covey.core import local_paths
from covey.state import fs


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
                text = str(item.path)
                if text.startswith("/var/tmp/"):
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
        self.assertEqual(local_paths.plugin_log_dir(data_dir, "demo", roots=roots), roots.logs_root / f"plugins-{dkey}" / "demo")
        self.assertEqual(local_paths.plugin_cache_dir(data_dir, "demo", roots=roots), roots.cache_root / f"plugins-{dkey}" / "demo")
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
        mocked_resolve.assert_called_once_with(environ={}, require_exec=True)
        self.assertEqual(got_deploy, base / "exec-cache" / "deploy-tmp" / dkey / "run1")

        # Path traversal guard on names.
        for bad in ("", ".", "..", "../escape", "a/b"):
            with self.assertRaises(ValueError):
                local_paths.plugin_cache_dir(data_dir, bad, roots=roots)

        # resolve_existing_log prefers new path, falls back to legacy when only legacy exists.
        new_log = self.root / "new.log"
        old_log = self.root / "old.log"
        self.assertEqual(local_paths.resolve_existing_log(new_log, old_log), new_log)
        old_log.write_text("legacy\n", encoding="utf-8")
        self.assertEqual(local_paths.resolve_existing_log(new_log, old_log), old_log)
        new_log.write_text("fresh\n", encoding="utf-8")
        self.assertEqual(local_paths.resolve_existing_log(new_log, old_log), new_log)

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


if __name__ == "__main__":
    unittest.main()
