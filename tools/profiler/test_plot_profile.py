"""Plot/data-integrity tests using SYNTHETIC fixtures, never benchmark data."""

import csv
import io
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import plot_profile as plot


def write_dicts(path, fields, rows):
    with open(str(path), "w", newline="") as dest:
        writer = csv.DictWriter(dest, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def storage_row(stamp, allocation=64, writes=1, complete=True, io_ok=True,
                phase="periodic"):
    row = dict(phase=phase, sample_monotonic_s=stamp,
               scan_start_monotonic_s=stamp - 0.01,
               scan_end_monotonic_s=stamp + 0.01, scan_ms=20,
               scan_complete=int(complete), io_status="ok" if io_ok else "not_running")
    for key in plot.STORAGE_VALUES:
        row[key] = int(allocation * plot.MIB)
    row["profiler_allocated_bytes"] = 4096
    row["tree_allocated_bytes"] += 8192
    row["app_logical_bytes"] += 100
    for key in plot.WRITE_COUNTERS:
        row[key] = int(writes * plot.MIB) if io_ok else ""
    row["process_cancelled_write_bytes"] = 0 if io_ok else ""
    return row


def make_fixture(root):
    root.mkdir(parents=True, exist_ok=True)
    plot.write_csv(root / "profile_tracking.csv",
                   ["seq", "frame", "sensor_time_s", "start_monotonic_s",
                    "end_monotonic_s", "latency_ms"],
                   [(0, i, 1000 + t, t, t + 1, 30 + i) for i, t in
                    enumerate([110, 120, 130, 140, 150, 159])])
    plot.write_csv(root / "profile_local_mapping.csv",
                   ["keyframe_time_s", "start_monotonic_s", "end_monotonic_s", "latency_ms"],
                   [(1000 + t, t, t + .2, 200) for t in [115, 125, 145]])
    plot.write_csv(root / "profile_loop_closing.csv",
                   ["start_monotonic_s", "end_monotonic_s", "latency_ms",
                    "region_detected", "loop_corrected"], [])
    plot.write_csv(root / "profile_memory.csv",
                   ["sample_monotonic_s", "elapsed_s", "rss_mib", "guest_used_pct"],
                   [(t, t - 100, 400 + t, 6 + (t - 100) / 100) for t in range(101, 170)])
    (root / "profile_run.json").write_text(json.dumps({
        "return_code": 0, "start_monotonic_s": 100, "end_monotonic_s": 170}))
    rows = [storage_row(98, 0, io_ok=False, phase="baseline"),
            storage_row(105, 0, 0), storage_row(115, 64, 1),
            storage_row(125, 80, 2, complete=False),
            storage_row(135, 96, io_ok=False), storage_row(145, 32, 4),
            storage_row(155, 0, 6), storage_row(165, 1, 7),
            storage_row(169, 2, io_ok=False, phase="final")]
    write_dicts(root / "profile_storage.csv", plot.STORAGE_COLUMNS, rows)


class PlotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def read_storage(self, rows):
        path = self.root / "storage.csv"
        write_dicts(path, plot.STORAGE_COLUMNS, rows)
        return plot.storage_records(path)

    def test_channel_independence_zero_and_gaps(self):
        rows = self.read_storage([
            storage_row(115, 0, 0), storage_row(125, 32, 1, complete=False),
            storage_row(135, 64, io_ok=False), storage_row(145, 16, 3)])
        values = plot.storage_plot_rows(rows, 110, 160)
        self.assertEqual(values[0]["app_allocated_bytes"], 0)
        self.assertEqual(values[0]["process_write_bytes"], 0)
        self.assertTrue(math.isnan(values[1]["app_allocated_bytes"]))
        self.assertEqual(values[1]["process_write_bytes"], 1)
        self.assertEqual(values[2]["app_allocated_bytes"], 64)
        self.assertTrue(math.isnan(values[2]["process_write_bytes"]))
        # Capacity can fall while cumulative writes continue growing.
        self.assertEqual(values[3]["app_allocated_bytes"], 16)
        self.assertEqual(values[3]["process_write_bytes"], 3)

    def test_scan_crossing_window_boundary_is_excluded(self):
        rows = self.read_storage([storage_row(110), storage_row(120), storage_row(160)])
        values = plot.storage_plot_rows(rows, 110, 160)
        self.assertEqual(len(values), 1)
        self.assertEqual(values[0]["time_pct"], 20)

    def test_io_is_not_rebased_or_extended_to_exit(self):
        rows = self.read_storage([storage_row(115, writes=10),
                                  storage_row(155, writes=12),
                                  storage_row(159, io_ok=False, phase="final")])
        values = plot.storage_plot_rows(rows, 110, 160)
        plot.export_resource(self.root, "io", values, "process_write_bytes", 110, 160, "mapping")
        report = json.loads((self.root / "io_plot_summary.json").read_text())
        self.assertEqual(report["first_observed_mib"], 10)
        self.assertEqual(report["last_observed_mib"], 12)
        self.assertEqual(report["last_observed_time_pct"], 90)
        self.assertEqual(report["gap_samples"], 1)
        with open(str(self.root / "io_plot.csv")) as source:
            exported = list(csv.DictReader(source))
        self.assertEqual(exported[-1]["process_write_mib"], "")

    def test_negative_delta_allowed_and_counter_regression_rejected(self):
        row = storage_row(115)
        row["app_allocated_delta_bytes"] = -4096
        self.assertEqual(len(self.read_storage([row])), 1)
        with self.assertRaisesRegex(ValueError, "decreased"):
            self.read_storage([storage_row(115, writes=2), storage_row(125, writes=1)])

    def test_unordered_clock_and_interior_corruption_rejected(self):
        with self.assertRaisesRegex(ValueError, "timestamps"):
            self.read_storage([storage_row(125), storage_row(115)])
        row = storage_row(125)
        row["app_allocated_bytes"] = "not a number"
        with self.assertRaisesRegex(ValueError, "malformed profile"):
            self.read_storage([storage_row(115), row, storage_row(135)])

    def test_only_damaged_final_record_is_discarded(self):
        self.read_storage([storage_row(115), storage_row(125)])
        path = self.root / "storage.csv"
        with open(str(path), "a") as dest:
            dest.write("periodic,13")
        with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(len(plot.storage_records(path)), 2)
            self.assertIn("discarded", stderr.getvalue())

    def test_missing_storage_explains_need_to_recollect(self):
        with self.assertRaisesRegex(ValueError, "Re-run with the updated"):
            plot.storage_records(self.root / "missing.csv")

    def test_actual_sampler_csv_is_accepted(self):
        from storage_profile import StorageProfiler
        monitor = StorageProfiler(self.root, [self.root])
        (self.root / "payload.bin").write_bytes(b"x" * 8192)
        monitor.sample("periodic")
        monitor.finish()
        rows = plot.storage_records(self.root / "profile_storage.csv")
        self.assertEqual(len(rows), 3)
        self.assertEqual(int(rows[-1]["app_logical_bytes"]), 8192)
        self.assertEqual(rows[-1]["process_write_bytes"], "")

    def test_cli_all_and_metric_specific_outputs(self):
        make_fixture(self.root)
        cases = [([], "profile_all"),
                 (["--metric", "latency"], "profile_latency"),
                 (["--metric", "memory", "--memory", "rss"], "profile_rss"),
                 (["--metric", "memory", "--memory", "guest"], "profile_guest"),
                 (["--metric", "storage"], "profile_storage"),
                 (["--metric", "storage", "--storage-scope", "tree"], "profile_storage_tree"),
                 (["--metric", "io"], "profile_io_writes"),
                 (["--metric", "io", "--io-counter", "wchar"], "profile_io_wchar"),
                 (["--metric", "storage", "--window", "run"], "profile_storage_full_run"),
                 (["--metric", "io", "--window", "run"], "profile_io_writes_full_run"),
                 (["--window", "run"], "profile_all_full_run")]
        output = self.root / "plots"
        for options, stem in cases:
            argv = ["plot_profile.py", "--run", str(self.root), "--output-dir", str(output),
                    "--title", "SYNTHETIC TEST DATA - NOT AN ORB-SLAM3 MEASUREMENT"] + options
            with self.subTest(stem=stem), mock.patch.object(sys, "argv", argv), \
                    mock.patch("sys.stdout", new_callable=io.StringIO), \
                    mock.patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(plot.main(), 0)
                for extension in ("png", "pdf"):
                    self.assertGreater((output / (stem + "." + extension)).stat().st_size, 1000)

        # Metric-specific memory and latency plots must not depend on storage CSV.
        (self.root / "profile_storage.csv").unlink()
        for options in (["--metric", "memory", "--memory", "rss"],
                        ["--metric", "latency"]):
            argv = ["plot_profile.py", "--run", str(self.root)] + options
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch("sys.stdout", new_callable=io.StringIO), \
                    mock.patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(plot.main(), 0)

        # The no-metric aggregate intentionally requires both memory and storage data.
        argv = ["plot_profile.py", "--run", str(self.root)]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            with self.assertRaises(SystemExit) as error:
                plot.main()
            self.assertEqual(error.exception.code, 2)
            self.assertIn("profile_storage.csv is missing", stderr.getvalue())

    def test_io_does_not_require_memory_csv_and_all_missing_is_error(self):
        make_fixture(self.root)
        (self.root / "profile_memory.csv").unlink()
        argv = ["plot_profile.py", "--run", str(self.root), "--metric", "io"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch("sys.stdout", new_callable=io.StringIO), \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(plot.main(), 0)
        write_dicts(self.root / "profile_storage.csv", plot.STORAGE_COLUMNS,
                    [storage_row(115, io_ok=False), storage_row(125, io_ok=False)])
        with mock.patch.object(sys, "argv", argv), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            with self.assertRaises(SystemExit) as error:
                plot.main()
            self.assertEqual(error.exception.code, 2)
            self.assertIn("fewer than two valid", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
