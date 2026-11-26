"""Filesystem and synthetic-process tests; no ORB-SLAM3 checkout required."""

import csv
import errno
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import run_profile
from storage_profile import StorageProfiler, read_process_io, scan_storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, name, size):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path

    def test_hard_links_and_overlapping_roots_count_once(self):
        path = self.write("cache/payload", 8192)
        os.link(str(path), str(self.root / "alias"))
        row = scan_storage([self.root, self.root / "cache", self.root])
        self.assertEqual(row["app_files"], 1)
        self.assertEqual(row["app_logical_bytes"], 8192)
        self.assertEqual(row["app_allocated_bytes"], path.stat().st_blocks * 512)
        self.assertEqual(row["scan_complete"], 1)

    def test_profiler_hardlink_not_misclassified_as_application(self):
        path = self.write("profile_tracking.csv", 100)
        os.link(str(path), str(self.root / "alias"))
        row = scan_storage([self.root], [path])
        self.assertEqual(row["profiler_logical_bytes"], 100)
        self.assertEqual(row["app_files"], 0)

    def test_symlink_target_not_followed_and_exclusion_is_subtree(self):
        self.write("cache/payload", 20)
        self.write("cache-other/payload", 30)
        os.symlink(str(self.root), str(self.root / "cycle"))
        row = scan_storage([self.root], excludes=[self.root / "cache"])
        self.assertEqual(row["app_logical_bytes"], 30)
        self.assertEqual(row["scan_complete"], 1)

    def test_sparse_file_logical_size_is_not_allocated_size(self):
        path = self.root / "sparse"
        with path.open("wb") as target:
            target.truncate(32 * 1024 * 1024)
        row = scan_storage([self.root])
        self.assertEqual(row["app_logical_bytes"], 32 * 1024 * 1024)
        self.assertEqual(row["app_allocated_bytes"], path.stat().st_blocks * 512)

    def test_missing_root_is_incomplete_not_valid_zero(self):
        row = scan_storage([self.root / "missing"])
        self.assertEqual(row["scan_complete"], 0)
        self.assertGreater(row["scan_races"], 0)

    def test_permission_error_is_visible(self):
        original = os.scandir
        def denied(path):
            if str(path) == str(self.root):
                raise PermissionError(errno.EACCES, "denied", str(path))
            return original(path)
        with mock.patch("storage_profile.os.scandir", side_effect=denied):
            row = scan_storage([self.root])
        self.assertEqual(row["scan_complete"], 0)
        self.assertEqual(row["scan_errors"], 1)

    def test_open_unlinked_descriptor_dedup_with_proc_fixture(self):
        path = self.write("unlinked", 4096)
        with path.open("rb") as source:
            path.unlink()
            info = os.fstat(source.fileno())
            real_scandir = os.scandir
            fake_fd_dir = "/proc/123456/fd"
            entries = [types.SimpleNamespace(path=fake_fd_dir + "/7"),
                       types.SimpleNamespace(path=fake_fd_dir + "/8")]
            class Entries:
                def __enter__(self):
                    return iter(entries)
                def __exit__(self, *args):
                    return False
            def scandir(where):
                return Entries() if where == fake_fd_dir else real_scandir(where)
            with mock.patch("storage_profile.os.scandir", side_effect=scandir), \
                    mock.patch("storage_profile.os.stat", return_value=info), \
                    mock.patch("storage_profile.os.readlink", return_value=str(path) + " (deleted)"):
                row = scan_storage([self.root], pid=123456)
            self.assertEqual(row["app_files"], 1)
            self.assertEqual(row["app_logical_bytes"], 4096)
            self.assertEqual(row["open_unlinked_allocated_bytes"], info.st_blocks * 512)

    @unittest.skipUnless(sys.platform.startswith("linux"), "native /proc test requires Linux")
    def test_real_linux_open_unlinked_file(self):
        path = self.write("unlinked", 4096)
        with path.open("rb") as source:
            path.unlink()
            row = scan_storage([self.root], pid=os.getpid())
            self.assertEqual(row["app_logical_bytes"], 4096)
            self.assertEqual(row["open_unlinked_allocated_bytes"], os.fstat(source.fileno()).st_blocks * 512)

    def test_io_unavailable_is_none_not_zero(self):
        with mock.patch("builtins.open", side_effect=PermissionError(errno.EACCES, "denied")):
            row = read_process_io(123)
        self.assertIsNone(row["process_write_bytes"])
        self.assertTrue(row["io_status"].startswith("unavailable"))

    def test_io_counters_are_preserved_separately(self):
        data = "rchar: 8\nwchar: 4096\nread_bytes: 0\nwrite_bytes: 8192\ncancelled_write_bytes: 4096\n"
        with mock.patch("builtins.open", side_effect=lambda *a, **kw: io.StringIO(data)):
            row = read_process_io(123)
        self.assertEqual(row["io_status"], "ok")
        self.assertEqual(row["process_write_bytes"], 8192)
        self.assertEqual(row["process_cancelled_write_bytes"], 4096)

    def test_grow_truncate_final_and_profiler_separation(self):
        monitor = StorageProfiler(self.root, [self.root], interval=0.01)
        payload = self.write("payload", 32768)
        monitor.sample("periodic")
        self.write("profile_tracking.csv", 20000)
        payload.write_bytes(b"x" * 100)
        report = monitor.finish()
        self.assertEqual(report["baseline"]["app_logical_bytes"], 0)
        self.assertEqual(report["final"]["app_logical_bytes"], 100)
        self.assertGreaterEqual(report["final"]["profiler_logical_bytes"], 20000)
        self.assertGreaterEqual(report["sampled_peak_app_allocated_bytes"], report["final"]["app_allocated_bytes"])
        with (self.root / "profile_storage.csv").open() as source:
            rows = list(csv.DictReader(source))
        self.assertEqual([r["phase"] for r in rows], ["baseline", "periodic", "final"])
        self.assertEqual(int(rows[-1]["app_logical_delta_bytes"]), 100)
        self.assertEqual(rows[-1]["process_write_bytes"], "")

    def test_background_thread_stops_and_final_captures_export(self):
        monitor = StorageProfiler(self.root, [self.root], interval=0.01)
        monitor.start(None)  # Portable lifecycle test; proc is tested separately.
        time.sleep(0.03)
        self.write("trajectory.txt", 500)
        report = monitor.finish()
        self.assertFalse(monitor.thread.is_alive())
        self.assertEqual(report["final"]["app_logical_bytes"], 500)
        self.assertGreaterEqual(report["samples"], 3)

    def test_failed_baseline_does_not_generate_valid_deltas(self):
        monitor = StorageProfiler(self.root, [self.root / "missing"])
        report = monitor.finish()
        self.assertIsNone(report["sampled_peak_app_allocated_delta_bytes"])
        self.assertIsNone(report["time_weighted_mean_app_allocated_bytes"])

    def test_worker_failure_is_reported_without_interpolating_gap(self):
        monitor = StorageProfiler(self.root, [self.root], interval=0.01)
        with mock.patch("storage_profile.scan_storage", side_effect=RuntimeError("fixture failure")):
            monitor.start(None)
            monitor.thread.join(timeout=2)
        self.assertFalse(monitor.thread.is_alive())
        report = monitor.finish()
        self.assertIn("fixture failure", report["sampler_error"])
        self.assertIsNone(report["time_weighted_mean_app_allocated_bytes"])

    def test_synthetic_runner_success_failure_and_disabled_sampler(self):
        # Exercise the real launcher with a small writer instead of SLAM.
        # /proc RAM is stubbed on macOS; this is not an ORB benchmark.
        orb = self.root / "orb"
        sequence = self.root / "sequence"
        for path in [orb / "Vocabulary", orb / "Examples/Stereo-Inertial",
                     sequence / "mav0/cam0/data", sequence / "mav0/cam1/data",
                     sequence / "mav0/imu0"]:
            path.mkdir(parents=True)
        for path in [orb / "Vocabulary/ORBvoc.txt",
                     orb / "Examples/Stereo-Inertial/EuRoC.yaml",
                     sequence / "mav0/imu0/data.csv", self.root / "times.txt"]:
            path.write_text("fixture")
        binary = orb / "Examples/Stereo-Inertial/stereo_inertial_euroc"
        def memory(path, keys):
            return {"VmRSS": 1024, "MemTotal": 2048, "MemAvailable": 1024}
        for tag, exit_code, disabled in [("ok", 0, False), ("failed", 7, False), ("off", 0, True)]:
            binary.write_text("#!" + sys.executable + "\n"
                "from pathlib import Path\nimport time, sys\n"
                "for name in ('profile_tracking.csv', 'profile_local_mapping.csv', 'profile_loop_closing.csv'):\n"
                "    Path(name).write_text('fixture\\n')\n"
                "Path('cache.bin').write_bytes(b'x' * 65536)\n"
                "time.sleep(0.05)\n"
                "Path('f_MH01_PROFILE.txt').write_text('final trajectory\\n')\n"
                "sys.exit({})\n".format(exit_code))
            binary.chmod(0o755)
            out = self.root / tag
            argv = ["run_profile.py", "--orb", str(orb), "--sequence", str(sequence),
                    "--times", str(self.root / "times.txt"), "--out", str(out),
                    "--interval", "0.01", "--storage-interval", "0.01"]
            if disabled:
                argv.append("--no-storage")
            with mock.patch.object(sys, "argv", argv), mock.patch.object(sys, "platform", "linux"), \
                    mock.patch("run_profile.read_kib", side_effect=memory), \
                    mock.patch("sys.stdout", new_callable=io.StringIO), \
                    mock.patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(run_profile.main(), exit_code)
            metadata = json.loads((out / "profile_run.json").read_text())
            self.assertEqual(metadata["return_code"], exit_code)
            self.assertEqual((out / "profile_storage.csv").exists(), not disabled)
            if not disabled:
                report = json.loads((out / "profile_storage_summary.json").read_text())
                self.assertEqual(report["final"]["app_logical_bytes"], 65536 + len("final trajectory\n"))


if __name__ == "__main__":
    unittest.main()
