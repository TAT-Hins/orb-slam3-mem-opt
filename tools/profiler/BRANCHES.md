# Memory optimization branches

Canonical repository: `/home/hins/orbslam3-lab/src/ORB_SLAM3`.
Upstream: `https://github.com/UZ-SLAMLab/ORB_SLAM3.git`, default `master`.
The migration verified HEAD `4452a3c4ab75b1cde34e5505a36ec3f9edcdc4c4`.

```text
upstream master
  mem_opt_base                 profiler-only initial commit
    mem_opt_phase_1_GDB        culled-KeyFrame payload changes and support repairs
    mem_opt_phase_2_dbow       compact vocabulary and inverted postings
```

Both feature branches retain their independent feature deltas. Measurement changes
are committed to `mem_opt_base` first. For the approved component-profiler batch,
rebase both feature branches onto the updated base (preserve recovery refs first). Keep functional changes on their respective
feature branches. Do not create another repository, source copy, or worktree for
routine configuration isolation. Switch branches sequentially in this checkout;
use separate binary directories and record source commit, switches and hashes.

## Base measurement commit

`ORB_KF_PROFILER` controls timing CSVs, lifecycle and payload-capacity observations.
Disabled event arguments are not evaluated. The base does not archive/release
payloads, defer retirement using queue guards, drain/join workers, or repair the
Jacobian expression. `GBAScope` in `KfProfile` only logs begin/end; it never waits.
Base UID fields in events use native KeyFrame IDs. Framework configurations use
their runtime archive UID; reset records and source/macro provenance must remain
visible rather than assuming identical UID spaces across configurations.

`shutdown_end` means Shutdown returned in the base; it does not establish worker
completion. The headless profiled example is a common experiment control.
The generated configuration and ORB/example/g2o binary outputs are under the
selected build directory. Upstream's ignored g2o config header is generated in
the single source tree, so configuration/build and branch switches are sequential.
These build/control changes are distinct from memory optimizations.

All maintained sampling, metric computation, aggregation, plotting and component
probe implementation is in `tools/profiler/`; see its README and CLI help.
Feature-only logging call sites invoke these common observers when the feature
exists. No feature branch contains a separate collector or competing metric rule.

## Feature switches (all default OFF)

| Branch | CMake option | Meaning |
| --- | --- | --- |
| all | ORB_KF_PROFILER | Timing/events/capacity observations |
| all | ORB_KF_ASAN | AddressSanitizer build controls, not an algorithm optimization |
| phase 1 | ORB_KF_QUEUE_GUARD | Protect queued KeyFrames from retirement |
| phase 1 | ORB_KF_COMPLETE_SHUTDOWN | Drain background work and wait for GBA accounting |
| phase 1 | ORB_KF_ARCHIVE | Persist retired payload before release |
| phase 1 | ORB_KF_RELEASE_GRID | G: release retired feature-lookup grids |
| phase 1 | ORB_KF_RELEASE_DESCRIPTORS | D: release retired descriptors |
| phase 1 | ORB_KF_RELEASE_BOW_INDEX | B: release retired BoW and feature direct index |
| phase 1 | ORB_KF_JACOBIAN_LIFETIME_FIX | Materialize Eigen temporary, a correctness repair |
| phase 2 | ORB_DBOW_COMPACT_VOCAB | Inline descriptors and flat vocabulary arrays |
| phase 2 | ORB_DBOW_COMPACT_INDEX | Compact ordered database posting pool |

Phase-1 release requires archive; archive requires queue guard and complete
shutdown. GDB/GD/GB reproduce the selected field combinations, with the documented
support switches. This is not a CSR grid implementation or on-demand reload.
Phase 2 inherits no phase-1 lifecycle, release, or Jacobian repair. Its posting
population is runtime SLAM state; a synthetic test population is not dataset data.

## Existing evidence and reproducibility limits

The phase-1 source derives from the macro-controlled midterm package; phase 2
ports the nine-path incremental layout change from the component study. No new
optimization or native vocabulary parser fix is introduced by this migration.
Historical sources/binaries and measured results retain their original identity;
they are not relabeled as measurements of these new commits. Phase-1 precision
divergence and reader-lifetime safety remain unresolved. Phase-2 component checks
do not prove full-SLAM accuracy, concurrency safety, or combined memory savings.
Use the same normalized text fixture in reference/compact component comparisons;
the upstream terminal-newline loader defect requires an explicit common policy
before a future full-SLAM comparison. Do not silently repair it in profiler-only.

Original uncommitted tracked/untracked files and index/worktree patches are backed
up in `/home/hins/orbslam3-lab/results/git-branch-reorganization-01/backup`.
The output directory also contains the migration manifest and verification logs.
Commits retain the configured user identity and end with `Assisted-by: Codex`.
