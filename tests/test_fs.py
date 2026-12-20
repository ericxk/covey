"""Tests for covey/state/fs.py: Linux mountinfo parsing, mount-aware symlink resolution and macOS statfs ABI."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from covey.state import fs


def _mount_line(
    mount_id: int,
    mountpoint: str,
    mnt_opts: str,
    fstype: str,
    super_opts: str,
    source: str = "src",
) -> str:
    return f"{mount_id} 1 0:{mount_id} / {mountpoint} {mnt_opts} - {fstype} {source} {super_opts}\n"


class MountinfoAndClassifyTest(unittest.TestCase):
    def test_octal_unescape_handles_all_mountinfo_escapes_in_single_pass(self):
        raw = r"/mnt/my\040share\011tab\012nl\134slash\134040literal"
        self.assertEqual(fs.unescape_mountinfo(raw), "/mnt/my share\ttab\nnl\\slash\\040literal")

    def test_parse_match_longest_prefix_overmount_and_merged_options(self):
        text = "".join([
            _mount_line(1, "/", "rw,relatime", "overlay", "rw,index=off,volatile"),
            _mount_line(2, "/opt/tmp", "ro,noatime", "ext4", "rw"),
            _mount_line(3, "/dev/shm", "rw,nosuid,noexec", "tmpfs", "rw,size=64m"),
            _mount_line(4, "/data", "rw", "ext4", "rw"),
            _mount_line(5, "/data", "rw", "nfs4", "rw,vers=4.1"),
            _mount_line(6, r"/mnt/my\040nas", "rw", "virtio_pfs_010309", "rw"),
            "malformed line without separator\n",
        ])
        mounts = fs.parse_mountinfo(text)
        self.assertEqual(len(mounts), 6)

        root = fs.match_mount("/home/user/work", mounts)
        self.assertEqual((root.mountpoint, root.fstype, "volatile" in root.options), ("/", "overlay", True))

        opt_tmp = fs.match_mount("/opt/tmp/sub", mounts)
        self.assertIn("ro", opt_tmp.options)
        self.assertIn("rw", opt_tmp.super_opts)

        # Boundary check: /opt/tmp2 must not match /opt/tmp.
        self.assertEqual(fs.match_mount("/opt/tmp2/sub", mounts).mountpoint, "/")

        # Overmount: later mount on identical mountpoint wins.
        data = fs.match_mount("/data/sub", mounts)
        self.assertEqual(data.fstype, "nfs4")

        spaced = fs.match_mount("/mnt/my nas/dir", mounts)
        self.assertEqual((spaced.mountpoint, spaced.fstype), ("/mnt/my nas", "virtio_pfs_010309"))

    def test_classify_tier_covers_network_memory_and_local_fuse_allowlist(self):
        for kind in ("tmpfs", "ramfs", "devtmpfs", "TMPFS"):
            self.assertEqual(fs.classify_tier(kind), "memory", kind)
        for kind in (
            "nfs",
            "nfs4",
            "nfs3",
            "cifs",
            "smbfs",
            "smb3",
            "virtiofs",
            "virtio_pfs_010309",
            "virtio_pfs_custom",
            "pfuse_010309.bds_fuse.bin",
            "pfuse_custom",
            "fuse",
            "fuse.sshfs",
            "fuse.s3fs",
            "fuse.juicefs",
            "osxfuse",
            "macfuse",
            "afpfs",
            "webdav",
        ):
            self.assertEqual(fs.classify_tier(kind), "network", kind)
        for kind in ("ext4", "xfs", "btrfs", "overlay", "apfs", "hfs", "fuseblk", "fuse.ntfs", "fuse.exfat", "fuse.encfs", "fuse.gocryptfs"):
            self.assertEqual(fs.classify_tier(kind), "local", kind)
        # On macOS, clearing MNT_LOCAL marks an otherwise local fstype as network.
        self.assertEqual(fs.classify_tier("apfs", mnt_local=False), "network")
        self.assertEqual(fs.classify_tier("fuseblk", mnt_local=False), "network")


class SafeResolveAndLinuxInspectTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_safe_resolve_expands_local_symlinks_and_stops_at_network_mount_without_syscalls(self):
        local_dir = self.root / "home"
        local_dir.mkdir()
        net_mount = self.root / "hung-nfs"
        # Intentionally do NOT create net_mount or touch it: inspect must never call lstat/stat/access/statvfs there.
        link_to_net = local_dir / ".cache"
        link_to_net.symlink_to(net_mount / "sub" / "cache")

        rel_target = local_dir / "real-local"
        rel_target.mkdir()
        rel_link = local_dir / "rel-link"
        rel_link.symlink_to("real-local")

        mountinfo = self.root / "mountinfo"
        mountinfo.write_text(
            "".join([
                _mount_line(1, "/", "rw", "ext4", "rw"),
                _mount_line(2, str(net_mount), "rw", "nfs4", "rw,hard"),
            ]),
            encoding="utf-8",
        )
        mounts = fs.read_mountinfo(mountinfo)

        # Relative symlink inside local mount expands cleanly.
        self.assertEqual(fs.safe_resolve(rel_link / "child" / ".." / "leaf", mounts), str(rel_target / "leaf"))

        real_lstat = os.lstat
        real_stat = os.stat
        real_access = os.access
        real_statvfs = os.statvfs
        net_prefix = str(net_mount)

        def guard(fn, name):
            def wrapped(p, *args, **kwargs):
                text = os.fspath(p)
                if text == net_prefix or text.startswith(net_prefix + "/"):
                    raise AssertionError(f"must not call {name} on network mount: {text}")
                return fn(p, *args, **kwargs)
            return wrapped

        with (
            mock.patch("covey.state.fs.os.lstat", side_effect=guard(real_lstat, "lstat")),
            mock.patch("covey.state.fs.os.stat", side_effect=guard(real_stat, "stat")),
            mock.patch("covey.state.fs.os.access", side_effect=guard(real_access, "access")),
            mock.patch("covey.state.fs.os.statvfs", side_effect=guard(real_statvfs, "statvfs")),
        ):
            resolved = fs.safe_resolve(link_to_net / "covey", mounts)
            self.assertEqual(resolved, str(net_mount / "sub" / "cache" / "covey"))

            info = fs.inspect(link_to_net / "covey", mountinfo=mountinfo)
            self.assertEqual(info.tier, "network")
            self.assertEqual(info.fstype, "nfs4")
            self.assertEqual(info.mountpoint, str(net_mount))
            self.assertEqual(info.path, str(net_mount / "sub" / "cache" / "covey"))
            self.assertFalse(info.readonly)
            self.assertTrue(info.writable)
            self.assertEqual(info.avail_bytes, -1)

            direct = fs.inspect(net_mount / "a" / "b", mountinfo=mountinfo)
            self.assertEqual(direct.tier, "network")
            self.assertTrue(fs.is_network(net_mount / "a", mountinfo=mountinfo))
            self.assertFalse(fs.is_local(net_mount / "a", mountinfo=mountinfo))

    def test_safe_resolve_bounds_symlink_loops_without_hanging(self):
        a = self.root / "a"
        b = self.root / "b"
        a.symlink_to(b)
        b.symlink_to(a)
        mounts = (fs.MountEntry("/", "ext4", frozenset({"rw"}), frozenset({"rw"})),)
        resolved = fs.safe_resolve(a / "tail", mounts)
        self.assertTrue(resolved.endswith("/tail"))

    def test_inspect_is_purely_read_only_and_merges_mnt_and_super_opts(self):
        ro_dir = self.root / "ro-mount"
        ro_dir.mkdir()
        local_dir = self.root / "local-mount"
        local_dir.mkdir()
        mem_dir = self.root / "mem-mount"
        mem_dir.mkdir()

        mountinfo = self.root / "mountinfo"
        mountinfo.write_text(
            "".join([
                _mount_line(1, "/", "rw", "overlay", "rw,volatile"),
                _mount_line(2, str(ro_dir), "ro,noatime", "ext4", "rw"),
                _mount_line(3, str(local_dir), "rw", "ext4", "rw,noexec"),
                _mount_line(4, str(mem_dir), "rw,noexec", "tmpfs", "rw"),
            ]),
            encoding="utf-8",
        )

        # Inspecting a missing nested child must never create any file or directory.
        missing_child = local_dir / "never-created" / "sub"
        info_local = fs.inspect(missing_child, mountinfo=mountinfo)
        self.assertFalse((local_dir / "never-created").exists())
        self.assertEqual(info_local.tier, "local")
        self.assertFalse(info_local.readonly)
        self.assertTrue(info_local.noexec)
        self.assertFalse(info_local.volatile)
        self.assertTrue(info_local.writable)
        self.assertGreaterEqual(info_local.avail_bytes, 0)

        info_ro = fs.inspect(ro_dir / "sub", mountinfo=mountinfo)
        self.assertTrue(info_ro.readonly)
        self.assertFalse(info_ro.writable)

        info_mem = fs.inspect(mem_dir, mountinfo=mountinfo)
        self.assertEqual(info_mem.tier, "memory")
        self.assertTrue(info_mem.noexec)

        # Real host /proc/self/mountinfo smoke on Linux.
        if sys.platform.startswith("linux") and os.path.exists("/proc/self/mountinfo"):
            host_root = fs.inspect("/")
            self.assertIn(host_root.tier, ("local", "memory", "network"))
            self.assertEqual(host_root.mountpoint, "/")
            if os.path.isdir("/dev/shm"):
                shm = fs.inspect("/dev/shm")
                self.assertEqual(shm.tier, "memory")

    def test_missing_mountpoint_never_borrows_root_statvfs_and_probe_network_opt_in(self):
        existing_net = self.root / "online-nfs"
        existing_net.mkdir()
        ghost_local = self.root / "ghost-local-mount"
        mountinfo = self.root / "mountinfo"
        mountinfo.write_text(
            "".join([
                _mount_line(1, "/", "rw", "ext4", "rw"),
                _mount_line(2, str(existing_net), "rw", "nfs4", "rw"),
                _mount_line(3, str(ghost_local), "rw", "ext4", "rw"),
            ]),
            encoding="utf-8",
        )
        # Missing mountpoint must not walk up to "/" and report root's writability/avail_bytes.
        ghost = fs.inspect(ghost_local / "sub", mountinfo=mountinfo)
        self.assertEqual(ghost.mountpoint, str(ghost_local))
        self.assertFalse(ghost.writable)
        self.assertEqual(ghost.avail_bytes, -1)

        # Network mount skips statvfs by default, reports real stats when probe_network=True.
        no_probe = fs.inspect(existing_net / "sub", mountinfo=mountinfo, probe_network=False)
        self.assertEqual(no_probe.avail_bytes, -1)
        probed = fs.inspect(existing_net / "sub", mountinfo=mountinfo, probe_network=True)
        self.assertTrue(probed.writable)
        self.assertGreaterEqual(probed.avail_bytes, 0)

        # Missing mountinfo file degrades safely via statvfs fallback.
        with self.assertLogs("covey.state.fs", level="WARNING"):
            fallback = fs.inspect(existing_net, mountinfo=self.root / "no-such-mountinfo")
        self.assertEqual(fallback.tier, "local")
        self.assertEqual(fallback.fstype, "")
        self.assertTrue(fallback.writable)


class DarwinStatfsAbiTest(unittest.TestCase):
    def test_darwin_statfs_struct_matches_64bit_abi_offsets(self):
        self.assertEqual(ctypes.sizeof(fs.DarwinStatfs), 2168)
        self.assertEqual(fs.DarwinStatfs.f_flags.offset, 64)
        self.assertEqual(fs.DarwinStatfs.f_fstypename.offset, 72)
        self.assertEqual(fs.DarwinStatfs.f_mntonname.offset, 88)

    def _make_fake_statfs(self, fstype: bytes, mountpoint: bytes, flags: int, bsize: int = 4096, bavail: int = 1000):
        def fake(raw_path, buf_ptr):
            buf = ctypes.cast(buf_ptr, ctypes.POINTER(fs.DarwinStatfs)).contents
            buf.f_bsize = bsize
            buf.f_bavail = bavail
            buf.f_flags = flags
            buf.f_fstypename = fstype
            buf.f_mntonname = mountpoint
            return 0
        return fake

    def test_intel_mac_prefers_statfs_inode64_from_libsystem(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sub"
            called: list[str] = []

            class FakeIntelLib:
                pass

            inode64 = self._make_fake_statfs(b"apfs", os.fsencode(tmp), fs.DARWIN_MNT_LOCAL, 4096, 2048)

            def wrapped_inode64(raw_path, buf_ptr):
                called.append("statfs$INODE64")
                return inode64(raw_path, buf_ptr)

            def forbidden_32bit(*_args):
                raise AssertionError("must prefer statfs$INODE64 over bare statfs when present")

            fake_lib = FakeIntelLib()
            setattr(fake_lib, "statfs$INODE64", wrapped_inode64)
            setattr(fake_lib, "statfs", forbidden_32bit)

            with (
                mock.patch("covey.state.fs.sys.platform", "darwin"),
                mock.patch("covey.state.fs.ctypes.CDLL", return_value=fake_lib) as cdll_mock,
            ):
                info = fs.inspect(target)

            cdll_mock.assert_called_once_with("/usr/lib/libSystem.B.dylib")
            self.assertEqual(called, ["statfs$INODE64"])
            self.assertEqual(info.fstype, "apfs")
            self.assertEqual(info.tier, "local")
            self.assertFalse(info.readonly)
            self.assertFalse(info.noexec)
            self.assertTrue(info.writable)
            self.assertEqual(info.avail_bytes, 4096 * 2048)

    def test_arm64_mac_falls_back_to_statfs_and_classifies_network_and_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            class FakeArmLib:
                pass

            smb_fn = self._make_fake_statfs(
                b"smbfs",
                b"/Volumes/team-share",
                fs.DARWIN_MNT_RDONLY | fs.DARWIN_MNT_NOEXEC,
                8192,
                512,
            )
            fake_lib = FakeArmLib()
            setattr(fake_lib, "statfs", smb_fn)

            with (
                mock.patch("covey.state.fs.sys.platform", "darwin"),
                mock.patch("covey.state.fs.ctypes.CDLL", return_value=fake_lib),
            ):
                info = fs.inspect(tmp)

            self.assertEqual(info.fstype, "smbfs")
            self.assertEqual(info.mountpoint, "/Volumes/team-share")
            self.assertEqual(info.tier, "network")
            self.assertTrue(info.readonly)
            self.assertTrue(info.noexec)
            self.assertFalse(info.writable)
            self.assertEqual(info.avail_bytes, 8192 * 512)

    def test_darwin_statfs_failure_falls_back_gracefully_to_statvfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch("covey.state.fs.sys.platform", "darwin"),
                mock.patch("covey.state.fs.ctypes.CDLL", side_effect=OSError("no dylib")),
                self.assertLogs("covey.state.fs", level="WARNING"),
            ):
                info = fs.inspect(tmp)
            self.assertEqual(info.tier, "local")
            self.assertEqual(info.fstype, "")
            self.assertTrue(info.writable)
            self.assertGreaterEqual(info.avail_bytes, 0)

    def test_darwin_dangling_symlink_into_network_volume_inspects_network_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            smb_vol = root / "smb-share"
            smb_vol.mkdir()
            dangling = root / "cache-link"
            dangling.symlink_to(smb_vol / "missing-child")
            probed_paths: list[bytes] = []

            class FakeLib:
                pass

            smb_fn = self._make_fake_statfs(b"smbfs", os.fsencode(str(smb_vol)), 0, 4096, 100)

            def record_statfs(raw_path, buf_ptr):
                probed_paths.append(raw_path)
                return smb_fn(raw_path, buf_ptr)

            fake_lib = FakeLib()
            setattr(fake_lib, "statfs$INODE64", record_statfs)
            with (
                mock.patch("covey.state.fs.sys.platform", "darwin"),
                mock.patch("covey.state.fs.ctypes.CDLL", return_value=fake_lib),
            ):
                info = fs.inspect(dangling)
            self.assertEqual(probed_paths, [os.fsencode(str(smb_vol))])
            self.assertEqual(info.tier, "network")
            self.assertEqual(info.fstype, "smbfs")


class DeviceShimAndProcfsNetworkFsSyncTest(unittest.TestCase):
    """Ensure self-contained device_shim.py and procfs.py agree with covey.state.fs on network filesystems."""

    def _load_device_shim(self):
        import importlib.util

        shim_path = Path(__file__).resolve().parents[1] / "covey" / "core" / "device_shim.py"
        spec = importlib.util.spec_from_file_location("_test_device_shim_isolated", shim_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_device_shim_network_fs_constants_and_classification_match_state_fs(self):
        shim = self._load_device_shim()
        self.assertTrue(fs.NETWORK_FS.issubset(set(shim.NETWORK_FS)), sorted(fs.NETWORK_FS - set(shim.NETWORK_FS)))
        self.assertEqual(tuple(getattr(shim, "NETWORK_FS_PREFIXES", ())), fs.NETWORK_FS_PREFIXES)
        self.assertEqual(set(getattr(shim, "LOCAL_FUSE_ALLOW", ())), set(fs.LOCAL_FUSE_ALLOW))

        samples = (
            "nfs",
            "nfs4",
            "nfs3",
            "cifs",
            "smbfs",
            "smb3",
            "afpfs",
            "webdav",
            "virtiofs",
            "virtio_pfs_010309",
            "virtio_pfs_custom",
            "pfuse_010309.bds_fuse.bin",
            "pfuse_custom",
            "fuse",
            "fuse.sshfs",
            "fuse.s3fs",
            "fuse.juicefs",
            "osxfuse",
            "macfuse",
            "ext4",
            "xfs",
            "btrfs",
            "overlay",
            "apfs",
            "fuseblk",
            "fuse.ntfs",
            "fuse.ntfs-3g",
            "fuse.exfat",
            "fuse.encfs",
            "fuse.gocryptfs",
            "tmpfs",
        )
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp).resolve() / "item"
            target.mkdir()
            for kind in samples:
                fake_mounts = f"src / ext4 rw 0 0\nsrc {target} {kind} rw 0 0\n"
                with mock.patch("builtins.open", mock.mock_open(read_data=fake_mounts)):
                    got_kind, is_net = shim.filesystem_of(str(target))
                expected = fs.classify_tier(kind) == "network"
                self.assertEqual(got_kind, kind)
                self.assertEqual(is_net, expected, f"device_shim mismatch for fstype={kind!r}")

    def test_procfs_network_and_filesystem_match_state_fs_and_preserve_missing_none(self):
        from covey.core import procfs

        self.assertTrue(fs.NETWORK_FS.issubset(set(procfs.NETWORK_FS)))
        for kind in (
            "nfs4",
            "virtio_pfs_010309",
            "pfuse_010309.bds_fuse.bin",
            "fuse.juicefs",
            "afpfs",
            "webdav",
            "ext4",
            "overlay",
            "fuseblk",
            "fuse.ntfs",
            "tmpfs",
        ):
            self.assertEqual(procfs.network(kind), fs.classify_tier(kind) == "network", kind)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            mountinfo = root / "mountinfo"
            mountinfo.write_text(
                _mount_line(1, "/", "rw", "ext4", "rw")
                + _mount_line(2, str(root / "cloud"), "rw", "virtio_pfs_010309", "rw"),
                encoding="utf-8",
            )
            self.assertEqual(procfs.filesystem(root / "cloud" / "state", mountinfo=mountinfo), "virtio_pfs_010309")
            self.assertIsNone(procfs.filesystem(root, mountinfo=root / "does-not-exist"))


if __name__ == "__main__":
    unittest.main()
