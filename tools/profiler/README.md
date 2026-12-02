# Canonical profiling tools

## Stereo-inertial input resolution observations

With `ORB_KF_PROFILER=ON`, the EuRoC stereo-inertial example appends
`stereo_imread_ms`, `left_width_px`, `left_height_px`, `right_width_px` and
`right_height_px` to `profile_tracking.csv`. The time covers the two
sequential `cv::imread` calls together, including file access and decoding.
The dimensions refer to the decoded inputs before rectification or resizing.
The existing Tracking and input preparation column definitions still apply.

In `profile_observations.csv`, each rectified pinhole stereo frame records
`rectified_stereo_features` after extraction (`count` left, `auxiliary` right)
and `rectified_stereo_depths` after matching and filtering (`count` finite
positive depths). Depth status 1 means matching completed, including when there
are zero valid depths. Status 0 with count 0 means matching was skipped because
the left feature list was empty. Join the two events by `object_id` and
`sensor_s`. For a single EuRoC sequence with unique timestamps, join to the
Tracking CSV via `sensor_time_s`. The row writes and depth count execute
inside the Tracking call and contribute to the measured latency.
Both hooks compile out with PF OFF. Historical files can lack these columns
and events. Their absence represents unavailable observations.

Approved makeup protocol: `observation_repeat_study.py --study-root DIR makeup`
first finishes the original schedule without replaying completed attempts, saves
an `original-45/` numerical/report snapshot, then appends new run numbers only
for arms below five joint primary-quality repetitions. `supplement-policy.json`
defines the approved metrics; `makeup-plan.json` durably extends the frozen
schedule without changing source, macros, binaries or inputs. Every eligible
original/added attempt enters its metric's statistics. No magnitude criterion
is used. Unexercised paths/optional unavailable counters and baseline's
non-joining shutdown do not trigger unlimited makeup. Unknown interrupted exits
need explicit inspected evidence in checkpoints/interruptions; no native return,
lifetime HWM or complete-run mean is fabricated. Original raw files remain
immutable. `supplement-state.json` reports the target counts. A per-study flock
prevents duplicate controllers. Launch a supervised, detached controller outside
an ephemeral execution namespace when a chat interruption would terminate that
namespace; controller-state.json records its PID. Plotting starts after native
collection finishes, never concurrently. Final plots identify makeup triangles
and cycle line styles for repeat numbers above five; original results remain
separately available. The controller restores the latest phase-2 branch at exit.

Controller recovery note: a failed native export can leave an empty observation
CSV. Empty diagnostics remain unavailable, not zero, and cannot discard the
other attempts. After a tools-only controller fix, commit on the base and rebase
both feature refs first. The controller then uses detached checkouts of the
frozen native-source commits so every repetition retains its original source,
binary and collector identity. The controller itself is loaded from the latest
common tools before these checkouts. No native source is changed or rebuilt for
such a fix. Original branch/source refs are preserved, and the latest phase-2
branch is restored at completion. Completed checkpoints republish partial
reports before any new native process starts.

## Common-baseline observation repetition

`observation_repeat_study.py --study-root DIR execute` runs an explicitly frozen
nine-arm plan: baseline, V, I, V+I, P, P+G, P+D, P+B, P+G+D+B, five processes
per arm. P is AR/QG/SD/JL with geometry retained and no release; it uses archive
mode. Release arms use reclaim. The single baseline is profiler-only mem_opt_base.
No V/I/G/D/B joint implementation is implied. Every arm uses PF/detail ON, with
the extra observation overhead explicit; historical measurements are not pooled.

The runner invokes the common build, collection, raw audit and observation
export tools. Reused artifacts must have identical non-tool source bytes and
verified hashes, with original compile identities retained. Builds, branch
switches and native processes are sequential in the canonical checkout.

Before the next process starts, each attempt receives an atomic audit/raw-hash
checkpoint and updated partial English/Chinese reports. Each arm has immutable
`checkpoints/groups/BUILD_ID/n1` through `n5` summaries/reports as it progresses.
`state.json` and `checkpoints/active.json` describe progress. Resume with the same
execute command: completed raw hashes are checked and attempts skipped; an
already-finished process can have its summary regenerated without native replay.
An interrupted process with unknown final outcome is retained and stops resume,
never silently overwritten or replaced. `checkpoint` rebuilds analysis from
finished raw attempts only. `analyze` renders independent PNG/PDF figures and
availability tables from the persisted per-run audit and common metric formulas.

New observations retain per-operation stage tables, CPU/fault/I/O deltas,
sampled stage peaks, actual BoW/query statistics, candidate/score distributions,
worker endpoints, state episodes/deadline overruns, resource curves and globally
aligned per-pose/one-second-pair errors. Per-run percentiles are averaged with
equal repetition weight. Missing and unexercised metrics differ from observed
zero counts. Phase peaks are sampled lower bounds; nested resources cannot be
summed; host PSI is not process-attributed. Input signatures are compared only
for identical descriptor inputs and the same vocabulary. Database state must
also agree before candidate order can establish equivalence. Neither successful
exit nor these measurements prove concurrency safety or trajectory equivalence.

## G/D/B supplement to the V/I full-SLAM observations

`supplement_study.py --study-root DIR execute` consumes a frozen five-arm plan
and sequentially builds and collects a profiler-only baseline, archive control,
G+D+B, G+D and G+B (five fresh-process attempts each). `analyze` reads those
25 attempts and the explicitly selected existing V/I study's 20 attempts,
reusing `audit_study.py` and its unchanged numeric definitions. Existing studies
are read-only. Tables/figures retain separate batch labels, per-metric exclusion
reasons, source/build identities and unverified background states. Archive
controls must archive successfully but must not release. G/D/B-to-archive
differences isolate the configured release contrast more narrowly than
G/D/B-to-profiler-only comparisons. They remain unpaired descriptive results.
The release/storage chart reports capacity proxies separately from physical RAM.
Use `python3 -m unittest discover -s tools/profiler -p test_supplement.py` for the
input-hash, archive-control and per-metric inclusion regressions.

All measurement implementation is committed on `mem_opt_base` first. Functional
branches inherit it; the approved component-profiler update rebases both branches.
Original root scripts and historical study tools are immutable evidence snapshots.

## Provenance and scope

`run_profile.py`, `storage_profile.py`, `plot_profile.py` and their two existing
tests are imported from the lab root. `trajectory_and_memory_reference.py` reuses
the corrected repeat-study-03 metric functions verbatim. `run_study.py`,
`audit_study.py`, `plot_study.py`, and `write_reports.py` adapt that study's tools:
source comes from this repository and builds from an explicit binary directory.
No script clones or copies a source tree. The old automatic 20-run scheduler and
old package validators are historical workflow code, not the maintained launcher.

Use `--study-root DIR` or `ORB_STUDY_ROOT` for every migrated study operation;
there is deliberately no historical results-directory default. Reports and plot labels use actual metadata, and source/build/switch/binary mixtures within one group are rejected. Build directories belonging to another commit/configuration are rejected. The GDB audit,
three-figure plot and bilingual report template expect the original four-group
plan schema plus reviewed `analysis/interpretation.json`; they are not generic
DBoW reports. All metric exclusions remain data-quality checks, not RAM benefit
acceptance gates. Preserve every attempt and retain high-error valid runs.

## Commands (not executed as experiments during migration)

```sh
python3 tools/profiler/build.py --build-dir /absolute/new/build --profile
python3 tools/profiler/run_study.py --help
python3 tools/profiler/run_study.py run --help
python3 tools/profiler/run_study.py --study-root /absolute/new/study run \
  --source baseline --variant baseline --mode baseline --build Release \
  --run baseline_r1 --switches '{}' --build-dir /absolute/new/build
python3 tools/profiler/audit_study.py --study-root /absolute/new/study
python3 tools/profiler/plot_study.py --study-root /absolute/new/study
python3 tools/profiler/write_reports.py --study-root /absolute/new/study
```

The collector defaults remain MH_01_easy, EuRoC stereo-inertial YAML, MH01
timestamps and ground truth. `--source`/`--variant` are labels, `--mode` is
baseline/pin/archive/reclaim, `--build` records Release/ASan, `--run` selects a new
run directory, `--switches` is a JSON object checked against CMake cache.
`--interval`/`--pss-interval` are seconds (0.1/1.0), `--timeout` seconds (1200).
`summarize RUN` recomputes the existing single-run summary; it does not replay.
For controlled vocabulary-layout comparisons, `run --vocabulary PATH` selects
one immutable, hashed text input for every arm. Use the existing normalized
ORBvoc fixture to avoid the upstream terminal-newline parser defect. The
collector retains its original default when this option is omitted.
`vi_study.py --study-root DIR` audits a four-arm baseline/V/I/V+I plan using
the common trajectory and memory definitions, then writes per-run/aggregate
tables, three PNG/PDF figures, and matching English/Chinese reports. It keeps
background completion separate from input-window data quality because these
branches do not include the phase-1 shutdown repair.
Full baseline background completion stays unverified: recording Shutdown return
or process exit does not join workers. New event observation adds overhead;
historical binaries/data are not relabeled as these new commits.

`build.py --help` documents build switches and dependency paths. Builds are
sequential in the one source checkout. Upstream g2o still generates its ignored
`Thirdparty/g2o/config.h`; g2o/ORB outputs go to the selected binary directory.
Do not configure concurrently while switching source branches.

`components.py` builds reference probes on every branch, and compact probes only
when the feature headers exist. It samples through the same external memory
functions and records component snapshots and wait4 peaks separately from SLAM
time-weighted windows. `--help` lists all probe and plotting parameters. Use the
same normalized vocabulary fixture for component comparisons; native upstream's
terminal-newline parser defect is not repaired by the profiler commit.


## Stage-resolved component study

`components.py build --out NEW_DIR --profile` enables `ORB_KF_PROFILER=1` in the
standalone probes. Omit `--profile` to compile optional phase events, process
resource counters and sampler handshakes out. Benchmark wall timers, deterministic
workloads and result checksums remain in both builds for hook-overhead checks.
This switch does not enable any memory optimization. `ORB_PROFILE_HAVE_COMPACT`
only permits compiling feature adapters on the DBoW branch; explicit
`reference`/`compact` probe modes select the implementation in the same executable.
These standalone modes are not CMake configurations of the full SLAM library.

```sh
python3 tools/profiler/components.py build --out /absolute/new/probes --profile
python3 tools/profiler/components.py study --probes /absolute/new/probes \
  --vocabulary /absolute/normalized/ORBvoc.txt --out /absolute/new/runs
python3 tools/profiler/components.py plot --study /absolute/new/runs \
  --out /absolute/new/analysis
python3 -m unittest discover -s tools/profiler -p test_components.py
```

The study defaults to five fresh processes/layout/case: vocabulary, large
synthetic index (W=971814/P=500000), and small index (W=256/P=64), 30 processes.
Modes alternate order between repeats; execution is sequential. The identical
file is read once before collection for a warm-cache protocol; caches are not
dropped. `--repeats` changes counts; `--interval`/`--pss-interval` (0.02/0.10 s)
control shared RSS/PSS cadence; `--timeout` (120 s) includes fixed sampler holds.
Build accepts `--cxx` (g++-7) and `--opencv-prefix` (/opt/opencv-4.4.0).
`measure` instead selects one `--component` and `--mode`, optionally synthetic
`--words`/`--postings` (971814/500000), with the same controls. `--vocabulary`
is required for vocabulary measurements. All output directories must be new.

Each held checkpoint collects three snapshots 50 ms apart. Primary snapshot
RSS/PSS are smaps_rollup Rss/Pss; the original common status RSS, common PSS,
anonymous RSS, swap and observation duration are also retained. Status RSS can
lag page accounting in short processes; do not substitute or adjust raw values.
Every operation records wall time; optional counters record user/system CPU,
minor/major faults, rchar/syscr/read_bytes. Logical I/O includes observer
bookkeeping and is not storage traffic. There are no internal parser-pass hooks:
loader phases bracket public calls and aggregate both compact streaming passes.
Native wait4 peak covers the entire component lifecycle including reload;
in-phase sampled peaks are lower bounds. Operation timing excludes checkpoint
waits and storage-capacity inspection. Per-phase weighted means require at least
0.2 s, five samples, 90% temporal coverage and no covered gap over 0.2 s.
Unavailable stages are recorded explicitly, not extrapolated.

Vocabulary queries use deterministic synthetic descriptors plus sampled actual
word descriptors; BoW/direct batches include construction and result hashing.
getWord bytes/checksums are equivalent, while returned ownership differs.
Index deletion retains original posting numbers divisible by ten; remaining
entries are spread across blocks, followed by refill, erase-all and clear.
A scan traverses all word heads as well as postings; it is not a measured SLAM
candidate query. List-node capacity assumes the documented 24-byte ABI; compact
storage includes allocated block/directory capacity. Slot occupancy is a layout
metric, not resident memory. std::vector::clear can retain native head capacity.
All failed attempts and raw logs are retained; no magnitude exclusions, automatic
replacement runs or hidden retries. One PNG/PDF per chart; separate metric files,
raw-derived equal-per-run means/sample SDs and counts. No full-SLAM accuracy,
Tracking latency, concurrency safety or additive total-memory benefit is implied.

Snapshot tables and figures retain both absolute memory and changes from the
same process's initial held snapshot. The latter still includes first-touch code,
library and allocator effects, especially in tiny synthetic cases; negative
changes are preserved. Separate hook ON/OFF controls use three repeats per
layout/switch/case, retain the common external sampler, and compare active
benchmark timers. ON additionally has held checkpoints, so these observations
are not an isolated causal estimate of observer cost. Measured binary commit
IDs stay in raw manifests even if only analysis code changes afterward.

Linux wait4 process peaks can include the pre-exec child launcher. A small-case
counter-origin control varies parent resident allocation while running the same
probe; preserve these raw peaks and flag launcher-dominated results. Do not
subtract an estimated launch floor or relabel status VmHWM/sampled peaks as an
exact replacement. smaps snapshots, status counters and native peaks retain their
different definitions. Large component peaks exceeding this launch contribution
still cover the entire declared workload, including replacement loading.

`ORB_COMPONENT_CHECKPOINT` is a macro so OFF also elides capacity/statistics
argument evaluation. The final OFF regression checks this with a side effect.
If correcting an OFF-only observation issue, retain earlier control attempts
under their original build identity and publish a separate final control
schedule; never overwrite or pool them. Main ON measurements keep their actual
binary provenance and need not be replayed when the compiled ON bytes match.

## One metric per figure and repeated supplement

Use the existing audited 45 attempts without changing prior outputs:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 tools/profiler/supplement_study.py \
  --study-root /home/hins/orbslam3-lab/results/gdb-vi-supplement-study-01 plot-metrics
```

This action verifies the frozen summary means/SD/effective counts, then creates
only `analysis/per-metric/`: 14 scalar-metric PNG/PDF pairs and two full RSS/PSS
curve pairs, `summary.csv`, `plot-data.csv`, curve CSVs, `manifest.json` and
`index.md`. Every figure has one shared axis across the six measured functional
configurations and their three controls. Batches and baselines remain separate;
there are no fabricated single-field or joint V/I/G/D/B runs. Dots retain
repeat order and gray markers retain excluded observations. Counts, operation
windows and capacity/disk/RAM distinctions are explicit.

A new repeat study may set `per_metric_figures: true` and `reuse_build_root`
to the previous study's `builds/`. `execute` verifies that all tracked files
outside `tools/profiler/` match the original compile commits and checks every
original runtime artifact hash before copying runtime bundles into the new
study. The original manifests, compile commits, configuration caches and
binary hashes are retained. `validated_source_commit` records the current
checkout separately from the original `commit`; reuse does not claim a new
compilation. The common collector still enforces clean committed sources,
PF ON, exact macro controls and library resolution. Old build directories
and results are read-only; the new runtime bundles are not build workspaces.
Both feature branches must be rebased onto the latest common base first.

`analyze` audits all new attempts plus the retained V/I batch and generates
independent figures and bilingual reports with data-derived exclusions and
counts. It does not replay SLAM. Failed/invalid attempts are preserved and
never replaced or excluded merely for a large error value.


## Stage-resolved full-SLAM observations

`ORB_KF_PROFILER` controls every new hook, including argument evaluation.
`run_study.py run --detail` additionally enables diagnostic descriptor-input,
BoW/direct-index digests, individual float score bit patterns and ordered
candidate records through `ORB_PROFILE_DETAIL=1`. Detail mode is a separate
measurement configuration with extra hashing/logging cost. It is OFF by default.
No vocabulary, matching, lifecycle or candidate-selection algorithm is changed.

`profile_observations.csv` schema 1 records one begin row (status -2) and one
completion row for each RAII scope, also on early return. Status 0/1 is explicit
failure/success when available; -1 means the scope has no claimed result.
Timing endpoints precede output serialization. Startup scopes add calling-thread
CPU/fault counters and process-wide `/proc/self/io` deltas; concurrent work and
observer I/O can contribute to the latter. Logical `rchar` is not disk traffic.
Failed observer writes are reported to stderr and subsequent `lost_rows` values;
missing final rows require audit, and an absent endpoint never proves completion.

Coverage: vocabulary public load, database construction, System construction,
Frame and KeyFrame BoW conversion, all maintained database candidate methods,
index add/erase/clear, relocalization, place recognition, geometric verification,
loop correction and map merge. Database timings include lock waiting and observer
work nested within the call. Candidate result hashes preserve order and keyframe
IDs; score records preserve float bits. Equal results require equal descriptor
inputs and equivalent map/database state; scheduling can legitimately alter that
state. No ground-truth place labels are generated, so these events alone do not
establish precision or recall. Shared getters and queue snapshots observe state;
no worker is joined, waited for, or functionally repaired by profiling.

The runner accepts `--sequence`, `--settings`, `--timestamps`, `--ground-truth`
and `--vocabulary`. Immutable input paths/hashes are saved and single-run
recomputation uses that run's inputs. Defaults retain MH01 stereo-inertial
behavior. `vi_study.py` remains a historical four-arm MH01 report; do not use its
hard-coded protocol for new datasets. `observation_analysis.py` works on an
explicit run and exports stage/diagnostic tables and per-pose ATE/one-second RPE
errors with one global no-scale SE(3) alignment (never per-segment realignment):

```sh
python3 tools/profiler/observation_analysis.py --run /absolute/new/run \
  --out /absolute/new/analysis --plots
python3 -m unittest discover -s tools/profiler -p test_observations.py
```

One separate PNG/PDF is written per operation type. Resource collection is in
`profile_resources.csv`, separate from the preserved legacy memory schema: CPU
ticks (convert using recorded clock tick rate), minor/major faults, process I/O,
and host memory PSI cumulative microseconds. Unavailable counters remain empty
with a reason; PSI is not process-attributed. Stage memory peaks are sampled
lower bounds; short stages do not acquire fabricated weighted means. Tracking
state episodes and time-budget overruns are exported; replay overruns do not
prove live dropped frames. The existing strict background-completion limit
remains in force even when input/trajectory checks pass.

`--cache-state uncontrolled|warm|external-cold` and `--cache-evidence TEXT`
record a declared protocol; the collector never drops caches. Normal pre-run
hashing reads the vocabulary and may warm its cache. `external-cold` requires
`--vocabulary-sha256 HASH`, skips pre-run vocabulary hashing and verifies it
after execution. This does not itself establish cold caches; preparation,
readahead, storage device and verification must be documented externally.
No protocol silently tunes memory limits, swap or system-wide caches.
Historical files remain readable with new metrics explicitly unavailable.
