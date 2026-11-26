"""Inherited numeric contracts; no SLAM or file-based measurements."""
from trajectory_and_memory_reference import weighted, percentiles, trajectory_metrics, validate_release_policy
def selftest():
    # No files, child processes, compilation, or measurements are created.
    r = [{"sample_s": t, "x": t} for t in (0, 1, 3)]
    a = weighted(r, "x", 0, 3, gap_limit=4)
    assert abs(a["mean"]-1.5) < 1e-12 and a["coverage"] == 1
    a = weighted(r, "x", 0, 3, gap_limit=1.5)
    assert abs(a["mean"]-0.5) < 1e-12 and abs(a["coverage"]-1/3) < 1e-12
    assert percentiles([])["p99_ms"] is None
    assert percentiles([1, 2, 3])["n"] == 3
    import numpy as np
    from unittest.mock import patch
    n = 201
    stamps = 1e12 + np.arange(n) * 5e7
    index = np.arange(n)
    positions = np.column_stack((np.sin(index/8.0), np.cos(index/13.0), index/10.0))
    estimate = np.column_stack((stamps, positions, np.zeros((n, 3)), np.ones(n)))
    ground = np.zeros((161, 17))
    ground[:, 0] = stamps[20:-20]
    ground[:, 1:4] = positions[20:-20]
    ground[:, 4] = 1
    def evaluate(poses):
        with patch.object(np, "loadtxt", side_effect=lambda path, **kw:
                          ground if str(path) == "gt" else poses):
            return trajectory_metrics("estimate", "gt", n, stamps/1e9)
    full = evaluate(estimate)
    assert full["pose_coverage"] == 1 and full["gt_pose_coverage"] == 1
    assert full["gt_eligible_input_frames"] == 161
    assert full["gt_unavailable_input_frames"] == 40
    assert full["ate_rmse_m_se3"] < 1e-10
    missing = evaluate(np.delete(estimate, [100, 101], axis=0))
    assert missing["pose_coverage"] >= .99 and missing["gt_pose_coverage"] < .99
    retired_row = dict(uid="7", descriptor_bytes="64", vector_capacity_bytes="112",
                       grid_capacity_bytes="80", feature_index_capacity_bytes="24",
                       bow_entries="2", feature_nodes="3")
    released_row = dict(uid="7", descriptor_bytes="0", vector_capacity_bytes="112",
                        grid_capacity_bytes="0", feature_index_capacity_bytes="0",
                        bow_entries="0", feature_nodes="0", value="168", status="1")
    reasons = []
    validate_release_policy({"retired": [retired_row], "released": [released_row]},
                            lambda ok, reason: reasons.append(reason) if not ok else None)
    assert not reasons
    for key, value, expected in (("vector_capacity_bytes", "0", "geometry_capacity_changed"),
                                 ("descriptor_bytes", "1", "releasable_payload_not_empty"),
                                 ("value", "169", "released_capacity_mismatch")):
        bad = dict(released_row)
        bad[key] = value
        reasons = []
        validate_release_policy({"retired": [retired_row], "released": [bad]},
                                lambda ok, reason: reasons.append(reason) if not ok else None)
        assert expected in reasons
    print("Numeric, trajectory and partial-release contract checks passed; no concurrency certification.")

if __name__=="__main__": selftest()
