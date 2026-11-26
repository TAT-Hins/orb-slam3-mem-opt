#!/usr/bin/env python3
"""Plot ORB-SLAM3 latency, memory, storage, and total I/O writes.

Compatible with Ubuntu 18.04's Python 3.6, python3-numpy, and python3-matplotlib.
"""

import argparse
import csv
import json
import math
from pathlib import Path
import statistics
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def records(path, expected_columns, validator=None, exact_header=True):
    """Read profile CSV, tolerating one damaged final record.

    The background ORB-SLAM3 threads can be stopped by process exit before a
    buffered CSV stream finishes flushing. Interior corruption is not safe to
    ignore, so only the last physical record may be discarded.
    """
    with open(str(path), newline="") as source:
        reader = csv.DictReader(source)
        header = reader.fieldnames or []
        if ((exact_header and header != expected_columns) or
                (not exact_header and not set(expected_columns).issubset(header)) or
                len(set(header)) != len(header)):
            raise ValueError("{}: unexpected CSV header {!r}; expected {!r}".
                             format(path, reader.fieldnames, expected_columns))
        numbered = [(reader.line_num, row) for row in reader]

    with open(str(path), "rb") as source:
        source.seek(0, 2)
        size = source.tell()
        if size:
            source.seek(-1, 2)
            ends_with_newline = source.read(1) in (b"\n", b"\r")
        else:
            ends_with_newline = False

    bad = []
    for index, (line_number, row) in enumerate(numbered):
        problem = None
        if None in row:
            problem = "extra columns"
        elif any(value is None for value in row.values()):
            problem = "missing columns"
        elif validator is not None:
            problem = validator(row)
        else:
            for column in expected_columns:
                value = row.get(column)
                if value is None or not value.strip():
                    problem = "missing {}".format(column)
                    break
                try:
                    if not math.isfinite(float(value)):
                        problem = "non-finite {}".format(column)
                        break
                except ValueError:
                    problem = "non-numeric {}".format(column)
                    break
        if index == len(numbered) - 1 and not ends_with_newline:
            problem = problem or "no final newline; record may be partial"
        if problem:
            bad.append((index, line_number, problem))

    if bad:
        if len(bad) == 1 and bad[0][0] == len(numbered) - 1:
            _, line_number, problem = bad[0]
            print("warning: {} line {} discarded ({})".
                  format(path, line_number, problem), file=sys.stderr)
            numbered.pop()
        else:
            details = ", ".join("line {}: {}".format(line_number, problem)
                                for _, line_number, problem in bad[:5])
            raise ValueError("{}: malformed profile data ({})".
                             format(path, details))
    return [row for _, row in numbered]


STORAGE_COLUMNS = [
    "phase", "sample_monotonic_s", "scan_start_monotonic_s",
    "scan_end_monotonic_s", "scan_ms", "scan_complete", "io_status",
    "app_allocated_bytes", "app_logical_bytes", "profiler_allocated_bytes",
    "tree_allocated_bytes", "app_allocated_delta_bytes", "process_write_bytes",
    "process_wchar", "process_cancelled_write_bytes",
]
STORAGE_VALUES = [
    "app_allocated_bytes", "app_logical_bytes", "profiler_allocated_bytes",
    "tree_allocated_bytes", "app_allocated_delta_bytes",
]
WRITE_COUNTERS = ["process_write_bytes", "process_wchar",
                  "process_cancelled_write_bytes"]
MIB = 1048576.0


def validate_storage(row):
    """Blank unavailable counters are expected, not zero or truncated records."""
    try:
        for key in STORAGE_COLUMNS[1:5]:
            if not math.isfinite(float(row[key])):
                return "non-finite {}".format(key)
        if row["phase"] not in ("baseline", "periodic", "final"):
            return "unknown phase"
        if row["scan_complete"] not in ("0", "1"):
            return "invalid scan_complete"
        if not row["io_status"]:
            return "missing io_status"
        if not (float(row["scan_start_monotonic_s"]) <=
                float(row["sample_monotonic_s"]) <=
                float(row["scan_end_monotonic_s"])) or float(row["scan_ms"]) < 0:
            return "invalid scan clock range"
        for key in STORAGE_VALUES + WRITE_COUNTERS:
            if row[key] != "":
                value = int(row[key])
                if value < 0 and key != "app_allocated_delta_bytes":
                    return "negative {}".format(key)
        if row["scan_complete"] == "1":
            for key in STORAGE_VALUES[:-1]:
                if row[key] == "":
                    return "complete scan missing {}".format(key)
        if row["io_status"] == "ok":
            for key in WRITE_COUNTERS:
                if row[key] == "":
                    return "valid I/O sample missing {}".format(key)
    except (ValueError, OverflowError):
        return "invalid numeric storage field"
    return None


def storage_records(path):
    if not path.is_file():
        raise ValueError("{} is missing. The old RAM-only runner cannot supply "
                         "storage/I/O history. Re-run with the updated "
                         "run_profile.py and storage_profile.py (without "
                         "--no-storage).".format(path))
    rows = records(path, STORAGE_COLUMNS, validate_storage, exact_header=False)
    previous_time = None
    previous_io = {}
    for row in rows:
        stamp = float(row["sample_monotonic_s"])
        if previous_time is not None and stamp <= previous_time:
            raise ValueError("{}: storage timestamps are not increasing".format(path))
        previous_time = stamp
        if row["io_status"] == "ok":
            for key in WRITE_COUNTERS:
                value = int(row[key])
                if key in previous_io and value < previous_io[key]:
                    raise ValueError("{}: {} decreased; check counter integrity "
                                     "before interpreting cumulative writes".format(path, key))
                previous_io[key] = value
    return rows


def storage_plot_rows(rows, first, last):
    """Keep only scans wholly inside the window; invalid channels stay gaps."""
    output = []
    for row in rows:
        if not (first <= float(row["scan_start_monotonic_s"]) <=
                float(row["scan_end_monotonic_s"]) <= last):
            continue
        stamp = float(row["sample_monotonic_s"])
        values = {"time_pct": 100.0 * (stamp - first) / (last - first),
                  "sample_monotonic_s": stamp,
                  "scan_ms": float(row["scan_ms"]),
                  "scan_complete": int(row["scan_complete"]),
                  "io_status": row["io_status"]}
        for key in STORAGE_VALUES + WRITE_COUNTERS:
            valid = (row["scan_complete"] == "1" if key in STORAGE_VALUES
                     else row["io_status"] == "ok")
            values[key] = (int(row[key]) / MIB if valid and row[key] != ""
                           else float("nan"))
        output.append(values)
    return output


def export_resource(out, stem, rows, key, first, last, window):
    """Export both channels in MiB; missing values remain empty in CSV."""
    fields = ["time_pct", "sample_monotonic_s", "scan_ms", "scan_complete", "io_status"]
    measures = STORAGE_VALUES + WRITE_COUNTERS
    names = ["app_allocated_mib", "app_logical_mib", "profiler_allocated_mib",
             "tree_allocated_mib", "app_allocated_delta_mib", "process_write_mib",
             "process_wchar_mib", "process_cancelled_write_mib"]
    write_csv(out / (stem + "_plot.csv"), fields + names,
              [[r[k] for k in fields] +
               [r[k] if math.isfinite(r[k]) else "" for k in measures] for r in rows])
    valid = [r for r in rows if math.isfinite(r[key])]
    report = {
        "window": window, "window_start_monotonic_s": first,
        "window_end_monotonic_s": last, "source_field": key, "unit": "MiB",
        "valid_samples": len(valid), "gap_samples": len(rows) - len(valid),
        "first_observed_time_pct": valid[0]["time_pct"],
        "last_observed_time_pct": valid[-1]["time_pct"],
        "first_observed_mib": valid[0][key], "last_observed_mib": valid[-1][key],
        "sampled_peak_mib": max(r[key] for r in valid),
        "max_scan_ms": max(r["scan_ms"] for r in rows),
        "notes": ["Samples outside or straddling the selected window are excluded.",
                  "Missing channels are gaps; no extrapolation to 0% or 100%.",
                  "I/O counters are cumulative since process start, not reset at first frame.",
                  "Last observed I/O is not an exact process-exit total."],
    }
    with open(str(out / (stem + "_plot_summary.json")), "w") as dest:
        json.dump(report, dest, indent=2, allow_nan=False)
        dest.write("\n")
    print("{}: {} valid samples, {} gaps; observed {:.2f}% to {:.2f}%; "
          "sampled peak {:.6f} MiB, last {:.6f} MiB".format(
              key, len(valid), len(rows) - len(valid), valid[0]["time_pct"],
              valid[-1]["time_pct"], report["sampled_peak_mib"], valid[-1][key]))


def write_csv(path, columns, rows):
    with open(str(path), "w", newline="") as dest:
        writer = csv.writer(dest)
        writer.writerow(columns)
        writer.writerows(rows)


def summary(values):
    if not values:
        return None
    return (len(values), statistics.mean(values),
            statistics.pstdev(values), statistics.median(values))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path,
                        help="directory produced by run_profile.py")
    parser.add_argument("--memory", choices=("rss", "guest"), default="rss",
                        help="with --metric memory: process RSS in MiB, or whole-guest used percent")
    parser.add_argument("--metric", choices=("latency", "memory", "storage", "io"),
                        help="render only this metric; omit to render all six panels")
    parser.add_argument("--storage-scope", choices=("app", "tree"), default="app",
                        help="storage: application files, or full selected tree including profiler")
    parser.add_argument("--io-counter", choices=("write_bytes", "wchar"), default="write_bytes",
                        help="I/O: storage-layer accounting (default), or successful write-call bytes")
    parser.add_argument("--window", choices=("mapping", "run"), default="mapping",
                        help="first-to-last frame (default), or full run including startup/shutdown")
    parser.add_argument("--output-dir", type=Path,
                        help="write plots/derived data here instead of the input run directory")
    parser.add_argument("--title", default="ORB-SLAM3  |  EuRoC MH_01_easy  |  Stereo-Inertial",
                        help="figure title")
    args = parser.parse_args()
    run = args.run.expanduser().resolve()
    out = args.output_dir.expanduser().resolve() if args.output_dir else run
    all_metrics = args.metric is None
    need_memory = all_metrics or args.metric == "memory"
    need_storage = all_metrics or args.metric in ("storage", "io")
    memory = []
    storage = []

    try:
        tracking = records(run / "profile_tracking.csv",
                           ["seq", "frame", "sensor_time_s",
                            "start_monotonic_s", "end_monotonic_s", "latency_ms"])
        mapping = records(run / "profile_local_mapping.csv",
                          ["keyframe_time_s", "start_monotonic_s",
                           "end_monotonic_s", "latency_ms"])
        closing = records(run / "profile_loop_closing.csv",
                          ["start_monotonic_s", "end_monotonic_s", "latency_ms",
                           "region_detected", "loop_corrected"])
        if need_memory:
            memory = records(run / "profile_memory.csv",
                             ["sample_monotonic_s", "elapsed_s", "rss_mib",
                              "guest_used_pct"])
        if need_storage:
            storage = storage_records(run / "profile_storage.csv")
        with open(str(run / "profile_run.json")) as source:
            metadata = json.load(source)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if len(tracking) < 2:
        parser.error("tracking data has fewer than two frames; check run.log")
    if metadata["return_code"] != 0:
        parser.error("ORB-SLAM3 run failed; check run.log")

    # "Execution" is the dataset-processing interval, excluding vocabulary
    # loading and trajectory writing. All clocks are Linux CLOCK_MONOTONIC.
    first = float(tracking[0]["start_monotonic_s"])
    last = float(tracking[-1]["end_monotonic_s"])
    if not first < last:
        parser.error("invalid tracking clock range")
    if not (metadata["start_monotonic_s"] - 1 <= first <= last <=
            metadata["end_monotonic_s"] + 1):
        parser.error("C++ and Python monotonic clocks do not agree")
    mapping_duration = last - first
    if args.window == "run":
        first = float(metadata["start_monotonic_s"])
        last = float(metadata["end_monotonic_s"])
        if not (math.isfinite(first) and math.isfinite(last) and first < last):
            parser.error("invalid full-run clock range")

    def percent(t):
        return 100.0 * (float(t) - first) / (last - first)

    tracking_rows = []
    for row in tracking:
        p = percent(row["end_monotonic_s"])
        if -0.1 <= p <= 100.1:
            tracking_rows.append((p, float(row["latency_ms"])))
    if not tracking_rows:
        parser.error("no tracking samples overlap the selected window")

    mem_rows = []
    if need_memory:
        for row in memory:
            p = percent(row["sample_monotonic_s"])
            if 0 <= p <= 100:
                mem_rows.append((p, float(row["rss_mib"]),
                                 float(row["guest_used_pct"])))
        if len(mem_rows) < 2:
            parser.error("fewer than two memory samples overlap the selected window")

    resource_rows = storage_plot_rows(storage, first, last) if need_storage else []
    storage_key = args.storage_scope + "_allocated_bytes"
    io_key = "process_" + args.io_counter

    def validate_resource(metric, key):
        valid = [row for row in resource_rows if math.isfinite(row[key])]
        if len(valid) < 2:
            parser.error("fewer than two valid {} samples wholly inside the {} window; "
                         "check scan_complete/io_status, shorten --storage-interval, "
                         "or use --window run".format(metric, args.window))
        gaps = len(resource_rows) - len(valid)
        if gaps:
            print("warning: {} invalid {} samples shown as gaps, not zeros".format(
                gaps, metric), file=sys.stderr)

    if all_metrics or args.metric == "storage":
        validate_resource("storage", storage_key)
    if all_metrics or args.metric == "io":
        validate_resource("io", io_key)

    samples = [
        ("Tracking", [float(r["latency_ms"]) for r in tracking]),
        ("Local Mapping", [float(r["latency_ms"]) for r in mapping]),
        ("Loop Correction", [float(r["latency_ms"]) for r in closing
                             if int(r["loop_corrected"]) == 1]),
    ]
    result = [(name, summary(values)) for name, values in samples]
    print("Mapping execution: {:.3f} s; plotted {} window: {:.3f} s".format(
        mapping_duration, args.window, last - first))
    for name, item in result:
        if item is None:
            print("{}: N/A (0 measured events)".format(name))
        else:
            n, mean, sd, median = item
            print("{}: n={}, mean={:.3f} ms, SD={:.3f} ms, median={:.3f} ms".
                  format(name, n, mean, sd, median))
    if need_memory:
        print("Memory samples within selected interval: {}".format(len(mem_rows)))

    out.mkdir(parents=True, exist_ok=True)
    suffix = "_full_run" if args.window == "run" else ""
    write_csv(out / ("profile_tracking_plot" + suffix + ".csv"),
              ["time_pct", "tracking_latency_ms"], tracking_rows)
    if need_memory:
        write_csv(out / ("profile_memory_plot" + suffix + ".csv"),
                  ["time_pct", "process_rss_mib", "guest_used_pct"], mem_rows)
    if all_metrics or args.metric == "storage":
        storage_export_stem = "profile_storage" + (
            "_tree" if args.storage_scope == "tree" else "") + suffix
        export_resource(out, storage_export_stem, resource_rows, storage_key,
                        first, last, args.window)
    if all_metrics or args.metric == "io":
        io_export_stem = ("profile_io_writes" if args.io_counter == "write_bytes"
                          else "profile_io_wchar") + suffix
        export_resource(out, io_export_stem, resource_rows, io_key,
                        first, last, args.window)
    write_csv(out / "profile_thread_summary.csv",
              ["thread_event", "n", "mean_ms", "sd_ms", "median_ms"],
              [(name, *item) if item else (name, 0, "", "", "")
               for name, item in result])

    if all_metrics:
        stem = "profile_all" + suffix
    elif args.metric == "latency":
        stem = "profile_latency" + suffix
    elif args.metric == "memory":
        stem = "profile_{}{}".format(args.memory, suffix)
    elif args.metric == "storage":
        stem = "profile_storage" + ("_tree" if args.storage_scope == "tree" else "") + suffix
    else:
        stem = ("profile_io_writes" if args.io_counter == "write_bytes"
                else "profile_io_wchar") + suffix

    plt.rcParams.update({"font.size": 9, "axes.spines.top": False,
                         "axes.spines.right": False})
    if all_metrics:
        fig, grid = plt.subplots(2, 3, figsize=(15, 8.4))
        axes = list(grid.ravel())
        panel_specs = ["thread", "tracking", "guest", "rss", "storage", "io"]
    elif args.metric == "latency":
        fig, grid = plt.subplots(1, 2, figsize=(10, 4.5))
        axes = list(grid)
        panel_specs = ["thread", "tracking"]
    else:
        fig, ax = plt.subplots(1, 1, figsize=(5.6, 4.5))
        axes = [ax]
        panel_specs = [args.metric]
    fig.suptitle(args.title)

    xlabel = "Time (% of Execution)" if args.window == "mapping" else "Time (% of Full Run)"
    window_title = "mapping run" if args.window == "mapping" else "full run"
    correction_positions = [percent(r["end_monotonic_s"]) for r in closing
                            if int(r["loop_corrected"]) == 1]

    def add_corrections(ax, with_label=False):
        for i, position in enumerate(correction_positions):
            ax.axvline(position, color="#8053a0", linestyle="--", linewidth=0.9,
                       alpha=0.75,
                       label="Loop correction" if with_label and i == 0 else None)

    def draw_thread(ax):
        colors = ("#3274a1", "#e1812c", "#3a9d5d")
        for i, ((name, item), color) in enumerate(zip(result, colors)):
            if item:
                n, mean, sd, _ = item
                ax.bar(i, mean, yerr=sd, color=color, capsize=4, width=0.68,
                       alpha=0.88)
                ax.text(i, mean + sd, "{:.1f} ms\nn={}".format(mean, n),
                        ha="center", va="bottom", fontsize=8)
            else:
                reason = "no correction" if name == "Loop Correction" else "no samples"
                ax.text(i, 0.5, "N/A\n{}".format(reason), ha="center",
                        va="bottom", fontsize=8, color="0.35")
        ax.set_xticks([0, 1, 2])
        ax.set_xticklabels(["Tracking", "Local\nMapping", "Loop\nCorrection"])
        ax.set_ylabel("Thread Latency (ms)")
        ax.set_title("Mean per event \u00b1 SD")
        ax.grid(axis="y", alpha=0.25)
        ax.set_axisbelow(True)
        max_bar = max([s[1] + s[2] for _, s in result if s] or [1])
        ax.set_ylim(0, max_bar * 1.28)

    def draw_tracking(ax):
        px = [r[0] for r in tracking_rows]
        py = [r[1] for r in tracking_rows]
        ax.plot(px, py, color="#3274a1", alpha=0.45, linewidth=0.55,
                label="Each frame")
        binned = [[] for _ in range(100)]
        for x, y in tracking_rows:
            binned[min(99, max(0, int(x)))].append(y)
        bx = [i + 0.5 for i, values in enumerate(binned) if values]
        by = [statistics.median(values) for values in binned if values]
        ax.plot(bx, by, color="#ad343e", linewidth=1.5,
                label="1% bin median")
        add_corrections(ax, with_label=True)
        ax.set(xlim=(0, 100), xlabel=xlabel,
               ylabel="Tracking Latency (ms)", title="Tracking over " + window_title)
        ax.grid(alpha=0.25)
        ax.legend(loc="upper right", frameon=False, fontsize=8)

    def draw_memory(ax, kind):
        mx = [r[0] for r in mem_rows]
        if kind == "rss":
            my = [r[1] for r in mem_rows]
            ylabel = "Memory Usage (MiB, process RSS)"
        else:
            my = [r[2] for r in mem_rows]
            ylabel = "Memory Usage (%, guest used)"
        ax.plot(mx, my, color="#3a9d5d", linewidth=1.4)
        add_corrections(ax)
        ax.set(xlim=(0, 100), xlabel=xlabel, ylabel=ylabel,
               title="Memory over " + window_title)
        ax.grid(alpha=0.25)

    def draw_resource(ax, metric):
        if metric == "storage":
            key = storage_key
            ylabel = "Storage Usage (MiB, allocated)"
            title = "Storage over " + window_title
        else:
            key = io_key
            ylabel = "Total I/O Writes (MiB, {})".format(args.io_counter)
            title = "Total I/O Writes over " + window_title
        mx = [r["time_pct"] for r in resource_rows]
        my = [r[key] for r in resource_rows]
        ax.plot(mx, my, color="#3a9d5d", linewidth=1.4, marker=".", markersize=2)
        top = ax.get_ylim()[1]
        ax.set_ylim(0, top if top > 0 else 1)
        add_corrections(ax)
        ax.set(xlim=(0, 100), xlabel=xlabel, ylabel=ylabel, title=title)
        ax.grid(alpha=0.25)

    for ax, spec in zip(axes, panel_specs):
        if spec == "thread":
            draw_thread(ax)
        elif spec == "tracking":
            draw_tracking(ax)
        elif spec in ("rss", "guest"):
            draw_memory(ax, spec)
        elif spec == "memory":
            draw_memory(ax, args.memory)
        else:
            draw_resource(ax, spec)

    scope = "application files" if args.storage_scope == "app" else "selected tree"
    resource_notes = []
    if all_metrics or args.metric == "storage":
        resource_notes.append("Storage: {}; sampled allocation, not an atomic snapshot.".format(scope))
    if all_metrics or args.metric == "io":
        resource_notes.append("I/O: process-wide counters since process start; last observed value, "
                              "not an exact exit total or NAND writes.")
    if resource_notes:
        resource_notes.append("Gaps are unavailable samples.")
    fig.text(0.5, 0.042 if resource_notes else 0.018,
             "Loop Correction: successful correction events only; asynchronous global BA is excluded.",
             ha="center", fontsize=8, color="0.35")
    if resource_notes:
        fig.text(0.5, 0.012, " ".join(resource_notes),
                 ha="center", fontsize=7.5, color="0.35")
    fig.tight_layout(rect=(0, 0.085 if resource_notes else 0.05, 1, 0.94))
    for extension in ("png", "pdf"):
        path = out / "{}.{}".format(stem, extension)
        fig.savefig(str(path), dpi=180)
        print(path)
    plt.close(fig)
    return 0


if __name__ == "__main__":
    sys.exit(main())
