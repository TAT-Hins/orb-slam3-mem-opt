"""Shared frozen numeric definitions from repeat study 03; no experiment launcher.
ATE: rigid SE(3), no scale; nearest GT <=10 ms; fixed-one-second RPE <=10 ms.
Memory windows and coverage retain the corrected historical definitions.
"""
import csv, io, math, os, time
from pathlib import Path
CAPACITY = ("descriptor_bytes", "vector_capacity_bytes", "grid_capacity_bytes", "feature_index_capacity_bytes")
MEM_FIELDS = (
    "sample_s", "read_ms", "rss_kib", "anon_kib", "file_kib", "shmem_kib",
    "hwm_kib", "swap_kib", "pss_kib", "pss_sample_s", "pss_read_ms", "pss_status",
    "mem_available_kib", "cached_kib", "dirty_kib", "writeback_kib",
    "system_swap_used_kib", "cpu_load1", "pswpin", "pswpout")

def kib(path):
    result = {}
    with open(str(path)) as f:
        for line in f:
            key, sep, rest = line.partition(":")
            if sep and rest.strip() and rest.strip().split()[0].isdigit():
                result[key] = int(rest.strip().split()[0])
    return result

def vmstat():
    with open("/proc/vmstat") as f:
        fields = dict(line.split() for line in f)
    return {k: int(fields[k]) for k in ("pswpin", "pswpout")}

def pss(pid):
    start = time.monotonic()
    try:
        rollup = Path("/proc/{}/smaps_rollup".format(pid))
        if rollup.exists():
            value = kib(rollup)["Pss"]
            source = "smaps_rollup"
        else:
            with open("/proc/{}/smaps".format(pid)) as f:
                value = sum(int(line.split()[1]) for line in f if line.startswith("Pss:"))
            source = "smaps"
        end = time.monotonic()
        return value, (start + end) / 2, 1000 * (end - start), source
    except (OSError, KeyError, ValueError) as error:
        return "", "", 1000 * (time.monotonic() - start), type(error).__name__

def sample_memory(pid, with_pss):
    start = time.monotonic()
    status = kib("/proc/{}/status".format(pid))
    system = kib("/proc/meminfo")
    counters = vmstat()
    end = time.monotonic()
    row = {
        "sample_s": (start + end) / 2, "read_ms": 1000 * (end - start),
        "rss_kib": status.get("VmRSS", ""), "anon_kib": status.get("RssAnon", ""),
        "file_kib": status.get("RssFile", ""), "shmem_kib": status.get("RssShmem", ""),
        "hwm_kib": status.get("VmHWM", ""), "swap_kib": status.get("VmSwap", ""),
        "pss_kib": "", "pss_sample_s": "", "pss_read_ms": "", "pss_status": "not_due",
        "mem_available_kib": system.get("MemAvailable", ""),
        "cached_kib": system.get("Cached", ""), "dirty_kib": system.get("Dirty", ""),
        "writeback_kib": system.get("Writeback", ""),
        "system_swap_used_kib": system["SwapTotal"] - system["SwapFree"],
        "cpu_load1": os.getloadavg()[0], "pswpin": counters["pswpin"],
        "pswpout": counters["pswpout"],
    }
    if with_pss:
        row["pss_kib"], row["pss_sample_s"], row["pss_read_ms"], row["pss_status"] = pss(pid)
    return row

def strict_rows(path, required):
    data = Path(path).read_bytes()
    if not data.endswith(b"\n"):
        raise ValueError("{}: missing final newline; no tail is silently discarded".format(path))
    reader = csv.DictReader(io.StringIO(data.decode("utf-8")))
    if not set(required).issubset(reader.fieldnames or []):
        raise ValueError("{}: missing required columns".format(path))
    rows = list(reader)
    if any(None in r or any(v is None for v in r.values()) for r in rows):
        raise ValueError("{}: damaged CSV record".format(path))
    return rows

def numeric(row, name):
    value = float(row[name])
    if not math.isfinite(value):
        raise ValueError("Non-finite " + name)
    return value

def weighted(rows, key, first, last, time_key="sample_s", gap_limit=0.4):
    import numpy as np
    samples = [(numeric(r, time_key), numeric(r, key)) for r in rows
               if r.get(key, "") != "" and r.get(time_key, "") != ""]
    if len(samples) < 2:
        return None
    a = np.asarray(samples)
    t, v = a[:, 0], a[:, 1]
    if np.any(np.diff(t) <= 0):
        raise ValueError("Non-increasing sample clock")
    lo, hi = max(first, t[0]), min(last, t[-1])
    if hi <= lo:
        return None
    inner = t[(t > lo) & (t < hi)]
    axis = np.concatenate(([lo], inner, [hi]))
    values = np.interp(axis, t, v)
    # Coverage excludes large gaps; values are not bridged for the integral.
    dt = np.diff(axis)
    original_gap = np.diff(t)
    good = dt <= gap_limit
    for i in range(len(dt)):
        middle = (axis[i] + axis[i + 1]) / 2
        j = min(max(int(np.searchsorted(t, middle)) - 1, 0), len(t) - 2)
        good[i] = good[i] and original_gap[j] <= gap_limit
    covered = float(dt[good].sum())
    mean = float((((values[:-1] + values[1:]) / 2 * dt)[good]).sum() / covered) if covered else None
    actual = v[(t >= first) & (t <= last)]
    return {"mean": mean, "coverage": covered / (last - first),
            "sampled_peak": float(actual.max()) if len(actual) else None,
            "max_gap_s": float(original_gap[(t[:-1] < hi) & (t[1:] > lo)].max())}

def percentiles(values):
    import numpy as np
    if not values:
        return {"n": 0, "mean_ms": None, "p50_ms": None, "p95_ms": None, "p99_ms": None}
    a = np.asarray(values)
    if not np.isfinite(a).all() or (a < 0).any():
        raise ValueError("Invalid latency")
    return {"n": len(a), "mean_ms": float(a.mean()), "p50_ms": float(np.percentile(a, 50)),
            "p95_ms": float(np.percentile(a, 95)), "p99_ms": float(np.percentile(a, 99))}

def trajectory_metrics(path, gt_path, frame_count, frame_times_s, with_details=False):
    import numpy as np
    estimate = np.loadtxt(str(path), ndmin=2)
    ground = np.loadtxt(str(gt_path), delimiter=",", comments="#", ndmin=2)
    if estimate.shape[1] != 8 or len(estimate) < 3:
        raise ValueError("Bad estimate trajectory")
    if not np.isfinite(estimate).all() or not np.isfinite(ground).all():
        raise ValueError("Non-finite trajectory")
    exported_count = len(estimate)
    te, tg = estimate[:, 0] / 1e9, ground[:, 0] / 1e9
    frame_times = np.asarray(frame_times_s, dtype=float)
    if len(frame_times) != frame_count or not np.isfinite(frame_times).all():
        raise ValueError("Invalid input frame times")
    if np.any(np.diff(frame_times) <= 0):
        raise ValueError("Input frame times not increasing")
    input_j = np.clip(np.searchsorted(tg, frame_times), 1, len(tg)-1)
    input_j -= (np.abs(tg[input_j-1]-frame_times) <
                np.abs(tg[input_j]-frame_times)).astype(int)
    eligible_count = int(np.sum(np.abs(tg[input_j]-frame_times) <= 0.01))
    if eligible_count == 0:
        raise ValueError("No input frame has ground truth within 10 ms")
    if np.any(np.diff(te) <= 0) or np.any(np.diff(tg) <= 0):
        raise ValueError("Trajectory timestamps not increasing")
    j = np.searchsorted(tg, te)
    j = np.clip(j, 1, len(tg) - 1)
    j -= (np.abs(tg[j - 1] - te) < np.abs(tg[j] - te)).astype(int)
    keep = np.abs(tg[j] - te) <= 0.01
    estimate, te, j = estimate[keep], te[keep], j[keep]
    if len(estimate) < 3 or len(np.unique(j)) != len(j):
        raise ValueError("Insufficient or duplicate ground-truth association")
    truth = ground[j]
    e, g = estimate[:, 1:4], truth[:, 1:4]
    ec, gc = e - e.mean(0), g - g.mean(0)
    u, _, vt = np.linalg.svd(ec.T.dot(gc))
    d = np.eye(3)
    d[2, 2] = np.linalg.det(vt.T.dot(u.T))
    rotation = vt.T.dot(d).dot(u.T)
    aligned = ec.dot(rotation.T) + g.mean(0)
    ate = float(np.sqrt(np.mean(np.sum((aligned - g) ** 2, axis=1))))
    def rotations(q):
        result = []
        for x, y, z, w in q:
            norm = math.sqrt(x*x + y*y + z*z + w*w)
            if norm < 1e-12:
                raise ValueError("Zero quaternion")
            x, y, z, w = x/norm, y/norm, z/norm, w/norm
            result.append([[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
                           [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
                           [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]])
        return np.asarray(result)
    er = rotations(estimate[:, 4:8])
    gr = rotations(truth[:, [5, 6, 7, 4]])
    errors, angles, pair_rows = [], [], []
    for i, stamp in enumerate(te):
        target = stamp + 1.0
        k = int(np.searchsorted(te, target))
        candidates = [x for x in (k-1, k) if i < x < len(te)]
        if not candidates:
            continue
        k = min(candidates, key=lambda x: abs(te[x] - target))
        if abs(te[k] - target) > 0.01:
            continue
        de = er[i].T.dot(e[k] - e[i])
        dg = gr[i].T.dot(g[k] - g[i])
        errors.append(float(np.linalg.norm(de-dg)))
        dr = gr[k].T.dot(gr[i]).dot(er[i].T).dot(er[k])
        angles.append(math.degrees(math.acos(float(np.clip((np.trace(dr)-1)/2, -1, 1)))))
        if with_details:
            pair_rows.append(dict(start_sensor_s=float(stamp),end_sensor_s=float(te[k]),
                                  translation_error_m=errors[-1],rotation_error_deg=angles[-1]))
    result = {"associated_poses": len(estimate), "exported_poses": exported_count,
            "pose_coverage": exported_count/float(frame_count),
            "gt_eligible_input_frames": eligible_count,
            "gt_unavailable_input_frames": frame_count-eligible_count,
            "gt_pose_coverage": len(estimate)/float(eligible_count),
            "ate_rmse_m_se3": ate, "rpe_delta_s": 1.0, "rpe_pairs": len(errors),
            "rpe_translation_rmse_m": float(np.sqrt(np.mean(np.square(errors)))) if errors else None,
            "rpe_rotation_rmse_deg": float(np.sqrt(np.mean(np.square(angles)))) if angles else None}
    if with_details:
        result['details'] = dict(alignment='single global rigid SE(3), no scale',
            poses=[dict(sensor_s=float(t),ate_m=float(__import__('numpy').linalg.norm(a-b)),
                        association_error_s=float(abs(t-tg[jj]))) for t,a,b,jj in zip(te,aligned,g,j)],
            rpe_pairs=pair_rows)
    return result

def validate_release_policy(by_kind, require):
    retired = {row["uid"]: row for row in by_kind.get("retired", [])}
    for row in by_kind.get("released", []):
        require(row["uid"] in retired, "release_without_retirement")
        if row["uid"] not in retired:
            continue
        before = retired[row["uid"]]
        require(int(row["status"]) == 1, "release_failure")
        require(int(row["vector_capacity_bytes"]) == int(before["vector_capacity_bytes"]),
                "geometry_capacity_changed")
        require(all(int(row[key]) == 0 for key in CAPACITY if key != "vector_capacity_bytes"),
                "releasable_payload_not_empty")
        require(int(row["bow_entries"]) == 0 and int(row["feature_nodes"]) == 0,
                "released_index_entries_remain")
        difference = sum(int(before[key])-int(row[key]) for key in CAPACITY)
        require(int(row["value"]) == difference and difference > 0,
                "released_capacity_mismatch")
