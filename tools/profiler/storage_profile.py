"""Low-frequency, external storage sampler. Python 3.6+, Linux target.

Counts the UNION of explicitly selected trees, not all files owned by a PID.
st_blocks * 512 is filesystem-reported allocation, NOT physical NAND writes.
Snapshots are non-atomic; sampled peaks are lower bounds on true peaks.
"""

import csv
import errno
import json
import os
from pathlib import Path
import stat
import threading
import time


PROFILER_NAMES = (
    "run.log", "profile_memory.csv", "profile_tracking.csv",
    "profile_local_mapping.csv", "profile_loop_closing.csv",
    "profile_run.json", "profile_storage.csv", "profile_storage_summary.json",
)
SIZE_FIELDS = (
    "app_logical_bytes", "app_allocated_bytes", "app_files",
    "profiler_logical_bytes", "profiler_allocated_bytes", "profiler_files",
    "directory_allocated_bytes", "symlink_allocated_bytes",
    "open_unlinked_allocated_bytes", "tree_allocated_bytes",
)
IO_FIELDS = ("rchar", "wchar", "read_bytes", "write_bytes",
             "cancelled_write_bytes")
CSV_FIELDS = (
    "phase", "sample_monotonic_s", "elapsed_s", "scan_start_monotonic_s",
    "scan_end_monotonic_s", "scan_ms", "scan_complete", "scan_errors",
    "scan_races", "first_error", "fd_scan_status",
) + SIZE_FIELDS + (
    "app_logical_delta_bytes", "app_allocated_delta_bytes", "io_status",
) + tuple("process_" + key for key in IO_FIELDS)


def absolute(path):
    return os.path.abspath(os.path.expanduser(str(path)))


def within(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def read_process_io(pid):
    values = {"process_" + key: None for key in IO_FIELDS}
    if pid is None:
        return dict(values, io_status="not_running")
    try:
        with open("/proc/{}/io".format(pid)) as source:
            for line in source:
                key, _, value = line.partition(":")
                if key in IO_FIELDS:
                    values["process_" + key] = int(value.strip())
        status = "ok" if all(v is not None for v in values.values()) else "partial"
    except (OSError, ValueError) as error:
        status = "unavailable:{}".format(getattr(error, "errno", "parse"))
    return dict(values, io_status=status)


def scan_storage(roots, profiler_paths=(), excludes=(), pid=None):
    """Count regular files once per (device,inode), without following links.

Only unlinked files still open by pid and whose proc-fd path is in scope are
added. Unlinked mmap-only files, other processes, and out-of-scope paths are
not covered. Directory and symlink blocks are separate from application data.
"""
    roots = tuple(absolute(p) for p in roots)
    excludes = tuple(absolute(p) for p in excludes)
    profiler_paths = set(absolute(p) for p in profiler_paths)
    result = {key: 0 for key in SIZE_FIELDS}
    result.update(scan_errors=0, scan_races=0, first_error="",
                  fd_scan_status="not_running" if pid is None else "ok")
    seen = set()
    profiler_inodes = set()

    def excluded(path):
        return any(within(path, root) for root in excludes)

    def problem(error):
        field = "scan_races" if error.errno in (errno.ENOENT, errno.ESTALE) else "scan_errors"
        result[field] += 1
        if not result["first_error"]:
            result["first_error"] = str(error)

    # Classify hard links to a known profiler file consistently, irrespective
    # of directory traversal order. Missing not-yet-created logs are normal.
    for path in profiler_paths:
        try:
            info = os.lstat(path)
            if stat.S_ISREG(info.st_mode):
                profiler_inodes.add((info.st_dev, info.st_ino))
        except OSError as error:
            if error.errno != errno.ENOENT:
                problem(error)

    def account_file(path, info, unlinked=False):
        identity = (info.st_dev, info.st_ino)
        if identity in seen:
            return
        seen.add(identity)
        group = "profiler" if (path in profiler_paths or identity in profiler_inodes) else "app"
        allocated = info.st_blocks * 512
        result[group + "_logical_bytes"] += info.st_size
        result[group + "_allocated_bytes"] += allocated
        result[group + "_files"] += 1
        if unlinked:
            result["open_unlinked_allocated_bytes"] += allocated

    pending = list(roots)
    while pending:
        path = pending.pop()
        if excluded(path):
            continue
        try:
            info = os.lstat(path)
            identity = (info.st_dev, info.st_ino)
            if identity in seen:
                continue
            if stat.S_ISREG(info.st_mode):
                account_file(path, info)
            elif stat.S_ISDIR(info.st_mode):
                seen.add(identity)
                result["directory_allocated_bytes"] += info.st_blocks * 512
                with os.scandir(path) as entries:
                    for entry in entries:
                        pending.append(entry.path)
            elif stat.S_ISLNK(info.st_mode):
                seen.add(identity)
                result["symlink_allocated_bytes"] += info.st_blocks * 512
        except OSError as error:
            problem(error)

    if pid is not None:
        try:
            with os.scandir("/proc/{}/fd".format(pid)) as descriptors:
                for descriptor in descriptors:
                    try:
                        info = os.stat(descriptor.path)
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 0:
                            continue
                        target = os.readlink(descriptor.path)
                        suffix = " (deleted)"
                        if target.endswith(suffix):
                            target = target[:-len(suffix)]
                        if (os.path.isabs(target) and not excluded(target)
                                and any(within(target, root) for root in roots)):
                            account_file(target, info, unlinked=True)
                    except OSError as error:
                        problem(error)
        except OSError as error:
            result["fd_scan_status"] = "unavailable:{}".format(error.errno)

    result["tree_allocated_bytes"] = sum(result[k] for k in (
        "app_allocated_bytes", "profiler_allocated_bytes",
        "directory_allocated_bytes", "symlink_allocated_bytes"))
    result["scan_complete"] = int(
        result["scan_errors"] == 0 and result["scan_races"] == 0
        and result["fd_scan_status"] in ("ok", "not_running"))
    return result


class StorageProfiler:
    """One observer thread; no directory scanning in Tracking or RAM sampling."""

    def __init__(self, out, roots, interval=1.0, excludes=()):
        self.out = Path(out)
        self.roots = tuple(str(Path(p).resolve()) for p in roots)
        self.excludes = tuple(absolute(p) for p in excludes)
        self.profiler_paths = tuple(str(self.out / p) for p in PROFILER_NAMES)
        self.interval = interval
        self.stop_event = threading.Event()
        self.thread = None
        self.pid = None
        self.failure = None
        self.started = time.monotonic()
        self.baseline = None
        self.previous = None
        self.final = None
        self.peak = None
        self.integral = 0.0
        self.coverage_s = 0.0
        self.samples = 0
        self.incomplete = 0
        self.last_io = None
        self.stream = open(str(self.out / "profile_storage.csv"), "x", newline="")
        self.writer = csv.DictWriter(self.stream, fieldnames=CSV_FIELDS)
        self.writer.writeheader()
        try:
            self.sample("baseline")
        except BaseException:
            self.stream.close()
            raise

    def sample(self, phase):
        start = time.monotonic()
        row = scan_storage(self.roots, self.profiler_paths, self.excludes, self.pid)
        io = read_process_io(self.pid)
        end = time.monotonic()
        stamp = (start + end) / 2.0
        row.update(io)
        row.update(phase=phase, sample_monotonic_s=stamp,
                   elapsed_s=stamp - self.started,
                   scan_start_monotonic_s=start, scan_end_monotonic_s=end,
                   scan_ms=1000.0 * (end - start))
        if phase == "baseline":
            self.baseline = dict(row)
        for measure in ("logical", "allocated"):
            row["app_{}_delta_bytes".format(measure)] = (
                row["app_{}_bytes".format(measure)] - self.baseline["app_{}_bytes".format(measure)]
                if row["scan_complete"] and self.baseline["scan_complete"] else None)
        self.writer.writerow(row)
        self.stream.flush()  # Visibility, not fsync: do not force device writes.
        self.samples += 1
        if row["scan_complete"]:
            value = row["app_allocated_bytes"]
            self.peak = value if self.peak is None else max(self.peak, value)
            if self.previous and self.previous["scan_complete"]:
                dt = stamp - self.previous["sample_monotonic_s"]
                self.integral += dt * (value + self.previous["app_allocated_bytes"]) / 2.0
                self.coverage_s += dt
        else:
            self.incomplete += 1
        if io["io_status"] == "ok":
            self.last_io = dict(io, sample_monotonic_s=stamp)
        self.previous = row
        if phase == "final":
            self.final = dict(row)

    def start(self, pid):
        self.pid = pid
        self.thread = threading.Thread(target=self._run, name="storage-profiler")
        self.thread.start()

    def _run(self):
        try:
            while not self.stop_event.is_set():
                self.sample("periodic")
                # Wait AFTER each scan: an expensive scan cannot cause an
                # unbounded catch-up loop. scan_ms exposes observer overhead.
                if self.stop_event.wait(self.interval):
                    break
        except Exception as error:
            self.failure = "{}: {}".format(type(error).__name__, error)

    def finish(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join()
        if self.failure:
            self.previous = None  # Do not interpolate across a failed sampler.
        self.pid = None  # Child has exited; counters are unavailable, NOT zero.
        try:
            self.sample("final")
        finally:
            self.stream.close()
        report = {
            "roots": self.roots, "excludes": self.excludes,
            "profiler_paths": self.profiler_paths,
            "interval_after_scan_s": self.interval, "samples": self.samples,
            "incomplete_samples": self.incomplete, "sampler_error": self.failure,
            "baseline": self.baseline, "final": self.final,
            "sampled_peak_app_allocated_bytes": self.peak,
            "sampled_peak_app_allocated_delta_bytes": (
                self.peak - self.baseline["app_allocated_bytes"]
                if self.peak is not None and self.baseline["scan_complete"] else None),
            "time_weighted_mean_app_allocated_bytes": (
                self.integral / self.coverage_s if self.coverage_s else None),
            "mean_covered_duration_s": self.coverage_s,
            "last_observed_process_io": self.last_io,
            "notes": [
                "All byte counts are bytes, not MiB; divide by 1048576 for MiB.",
                "Mean spans baseline to final on adjacent complete samples only.",
                "Peaks and means are sample estimates, not exact event accounting.",
                "I/O is process-wide, includes its profiler writes, and may miss its final tail.",
                "Allocation is st_blocks * 512, not NAND writes or whole-volume usage.",
                "Files outside roots and unlinked mmap-only files are not counted.",
            ],
        }
        with open(str(self.out / "profile_storage_summary.json"), "x") as target:
            json.dump(report, target, indent=2)
            target.write("\n")
        return report
