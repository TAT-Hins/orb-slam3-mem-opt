#!/usr/bin/env python3
"""Replay one EuRoC sequence and sample process memory and output storage.

Compatible with Ubuntu 18.04's Python 3.6; no third-party modules required.
"""

import argparse
import csv
import json
import math
from pathlib import Path
import subprocess
import sys
import time

from storage_profile import StorageProfiler


def read_kib(path, keys):
    wanted = set(keys)
    found = {}
    with open(path, "r") as source:
        for line in source:
            name, sep, value = line.partition(":")
            if sep and name in wanted:
                found[name] = int(value.strip().split()[0])
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orb", required=True, type=Path,
                        help="ORB_SLAM3 source/build directory")
    parser.add_argument("--sequence", required=True, type=Path,
                        help="EuRoC sequence directory containing mav0")
    parser.add_argument("--times", required=True, type=Path,
                        help="MH01.txt camera timestamp list")
    parser.add_argument("--out", required=True, type=Path,
                        help="new directory for this profiling run")
    parser.add_argument("--interval", type=float, default=0.1,
                        help="memory sampling interval in seconds (default 0.1)")
    parser.add_argument("--settings", type=Path,
                        help="optional YAML settings; defaults to Stereo-Inertial/EuRoC.yaml")
    parser.add_argument("--storage-root", action="append", type=Path, default=[],
                        help="tree to measure, repeatable; default: --out only")
    parser.add_argument("--storage-exclude", action="append", type=Path, default=[],
                        help="path/subtree to exclude, repeatable")
    parser.add_argument("--storage-interval", type=float, default=1.0,
                        help="seconds between storage scans (default 1.0)")
    parser.add_argument("--no-storage", action="store_true",
                        help="disable storage sampling for an observer-overhead control run")
    args = parser.parse_args()

    orb = args.orb.expanduser().resolve()
    sequence = args.sequence.expanduser().resolve()
    times = args.times.expanduser().resolve()
    out = args.out.expanduser().resolve()
    if not sys.platform.startswith("linux"):
        parser.error("run_profile.py requires Linux /proc; run it in the Ubuntu VM")
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be finite and positive")
    if not math.isfinite(args.storage_interval) or args.storage_interval <= 0:
        parser.error("--storage-interval must be finite and positive")
    binary = orb / "Examples/Stereo-Inertial/stereo_inertial_euroc"
    vocab = orb / "Vocabulary/ORBvoc.txt"
    settings = (args.settings.expanduser().resolve() if args.settings else
                orb / "Examples/Stereo-Inertial/EuRoC.yaml")
    storage_roots = [p.expanduser().resolve() for p in args.storage_root] or [out]
    storage_excludes = [p.expanduser().resolve() for p in args.storage_exclude]
    if not args.no_storage:
        for root in storage_roots:
            if root != out and not root.is_dir():
                parser.error("storage root must already be a directory: {}".format(root))
            if any(root == p or p in root.parents for p in storage_excludes):
                parser.error("storage root is excluded: {}".format(root))
    required = [binary, vocab, settings, times,
                sequence / "mav0/cam0/data", sequence / "mav0/cam1/data",
                sequence / "mav0/imu0/data.csv"]
    for path in required:
        if not path.exists():
            parser.error("missing input: {}".format(path))
    if out.exists():
        parser.error("output directory exists; choose a new --out: {}".format(out))
    out.mkdir(parents=True)

    command = [str(binary), str(vocab), str(settings), str(sequence),
               str(times), "MH01_PROFILE"]
    storage = (None if args.no_storage else StorageProfiler(
        out, storage_roots, args.storage_interval, storage_excludes))
    storage_report = None
    process = None
    interrupted = False
    start = time.monotonic()
    try:
        with open(str(out / "run.log"), "w") as log:
            process = subprocess.Popen(command, cwd=str(out), stdout=log,
                                       stderr=subprocess.STDOUT)
            if storage:
                storage.start(process.pid)
            with open(str(out / "profile_memory.csv"), "w", newline="") as dest:
                writer = csv.writer(dest)
                writer.writerow(["sample_monotonic_s", "elapsed_s", "rss_mib",
                                 "guest_used_pct"])
                next_sample = start
                while process.poll() is None:
                    now = time.monotonic()
                    try:
                        proc_mem = read_kib("/proc/{}/status".format(process.pid),
                                            ["VmRSS"])
                        guest_mem = read_kib("/proc/meminfo",
                                             ["MemTotal", "MemAvailable"])
                        if "VmRSS" in proc_mem and all(k in guest_mem for k in
                                                      ("MemTotal", "MemAvailable")):
                            total = guest_mem["MemTotal"]
                            writer.writerow([
                                "{:.9f}".format(now),
                                "{:.6f}".format(now - start),
                                "{:.6f}".format(proc_mem["VmRSS"] / 1024.0),
                                "{:.6f}".format(100.0 *
                                    (total - guest_mem["MemAvailable"]) / total),
                            ])
                    except (FileNotFoundError, ProcessLookupError):
                        break
                    next_sample += args.interval
                    time.sleep(max(0.0, next_sample - time.monotonic()))
            code = process.wait()
    except KeyboardInterrupt:
        interrupted = True
        code = 130
    finally:
        # Do not leave a child running if collection fails or is interrupted.
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if storage:
            storage_report = storage.finish()
    end = time.monotonic()
    metadata = {"command": command, "pid": process.pid if process else None,
                "start_monotonic_s": start, "end_monotonic_s": end,
                "wall_duration_s": end - start, "memory_interval_s": args.interval,
                "return_code": code, "interrupted": interrupted,
                "storage_enabled": storage is not None,
                "storage_interval_s": args.storage_interval,
                "storage_roots": [str(p) for p in storage_roots],
                "storage_excludes": [str(p) for p in storage_excludes]}
    with open(str(out / "profile_run.json"), "w") as dest:
        json.dump(metadata, dest, indent=2)
        dest.write("\n")
    if storage_report:
        print("Storage samples: {}; incomplete: {}; see {}".format(
            storage_report["samples"], storage_report["incomplete_samples"],
            out / "profile_storage_summary.json"))
        if storage_report["sampler_error"]:
            print("Storage sampler failed: " + storage_report["sampler_error"],
                  file=sys.stderr)
            return code or 1
    if code:
        print("ORB-SLAM3 exited with code {}; see {}".format(code, out / "run.log"),
              file=sys.stderr)
        return code
    expected = ["profile_tracking.csv", "profile_local_mapping.csv",
                "profile_loop_closing.csv", "f_MH01_PROFILE.txt"]
    missing = [name for name in expected if not (out / name).is_file()]
    if missing:
        print("Profiling outputs missing: {}. Check patch and rebuild.".format(
            ", ".join(missing)), file=sys.stderr)
        return 1
    print("Profiling complete: {} ({:.1f} s)".format(out, end - start))
    return 0


if __name__ == "__main__":
    sys.exit(main())
