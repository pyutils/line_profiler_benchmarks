# Historical campaigns

## Purpose

Measure the same workloads on historical line_profiler source tags, using a
matrix of CPython builds on one reference host. A historical campaign is not a
collection of reported numbers from unrelated machines. Every completed cell
links to raw paired timings and correctness checks. The dataset submodule is
named and mounted exactly as its repository, at
`submodules/line_profiler_benchmarks_data`.

## Initial reference matrix

The initial default is deliberately conservative: latest patch release per
minor series from 4.1 onwards, plus local HEAD. At the time of PR #450's merge,
the repository tags are v4.1.3, v4.2.0, v5.0.2, v5.1.0. Add the exact pre-PR
commit with `--ref 958d4a8dfa242f6c1d601bade6d493f9f466a518`. Tags and classifiers
are discovered from the target checkout at planning time; future release tags
will be included in new plans. Python 3.10 through 3.14 are the default columns.
A newer interpreter can be explicitly selected with `--python` if installed and
supported by the harness. A plan records the exact patch version, compiler,
platform, CPU, affinity, governor and Python build, not just the minor selector.

Start with `auto` backend, `wrap=off`, `tsc=auto` to measure the default user
experience. To isolate changes in the implementation from changing defaults,
run a second plan with a fixed legacy backend and TSC off. This is separate
because the monitoring and legacy backends need not deliver identical events.

```bash
python -m lpbench historical --backend legacy --tsc off \
    --plan results/historical-legacy/plan.json
python -m lpbench matrix --plan results/historical-legacy/plan.json
```

Use `--all-releases` to include patch releases. `--since` and `--through`
select a numeric inclusive range. Use `--no-head` when measuring releases only.
Earlier 3.x/4.0 tags may require different build pins; e.g. v4.0.3 declares a
Cython upper bound. Do not silently mix a different toolchain into a plan:
create a separate plan with explicit `--cython-version`, `--setuptools-version`
and `--wheel-version`. This first implementation does not promise to build all
historical source trees or support Python <3.10. It records a build failure
rather than rewriting historical sources or silently installing another version.

## Measurement semantics

* `ratio`: median paired profiled/unprofiled elapsed-time ratio.
* `profiled`: median wall time with profiling enabled.
* `control`: median wall time without profiling.
* `added`: median paired difference (can be negative due to noise).

All four are useful because an interpreter upgrade can improve ordinary Python
performance while changing the ratio. A matrix marks the actual backend for
every valid cell. Compare rows of one Python column and fixed backend/toolchain
for regression decisions. Cross-interpreter comparisons answer a different
question: how the user's end-to-end experience changed.

The new adapter allows legacy-only releases without `_diagnostics` or
`wrap_trace` to run unchanged. Requested unsupported wrapping/monitoring is an
explicit error. Cython cases are optional; a failed fixture build preserves
Python cases and is recorded as a fixture failure. The modern backend's known
concurrent-session failure remains visible as an error/invalid observation.
The suite fingerprint now includes the adapter and fixture sources. Earlier raw
runs stay unchanged; do not compare them as if measured with this new suite.

## Lifecycle and provenance

`historical --plan-only` creates a local JSON plan, without building. `--resume`
reuses that exact plan; changing flags requires a new plan file. Each selected
cell invokes the existing `campaign` machinery, writes logs and raw records in
`results/.../cells/<campaign-id>/<cell-id>/attempt-NNN/`, and checkpoints the
manifest. A pre-build failure is `failed`; absent classifier support is
`not-selected`; incomplete executions are `pending` or `running`; a completed
record is `measured` with counts of `ok`, `invalid`, `error`, and `skipped` cases.
A `measured` cell may contain correctness failures. Those measurements are
retained and excluded from numeric summaries. Only pre-measurement failed cells
are retried by `--retry-failed`; create a new plan to repeat a completed cell.
Run one writer per plan. Resume validates that the workload fingerprint and host/
interpreter metadata match the plan, and can recover a finished measurement
written before the last checkpoint. Interrupted build logs remain local.

Published observations remain immutable JSON files in `runs/<machine>/`;
portable manifests are `campaigns/<campaign-id>/manifest.json`, with references
relative to `runs/`. Manifest checkpoints can advance; run files never do.
Local source/interpreter paths and log paths are stripped from the manifest;
raw diagnostics may still contain machine-specific paths. Review before pushing.

`campaigns` lists manifests. `matrix --campaign ID` reads the archived plan.
`matrix --all-cases --csv results/historical.csv` exports a long-form table,
including failed and skipped combinations, actual backends, timer selection,
run IDs, and raw-summary nanosecond metrics. Reports are generated on demand,
not committed as authoritative observations.

`compare` and `regress` retain strict compatibility checks, including suite,
interpreter, backend, configuration, and build toolchain. Historical backfills
are ordered by when measured, not by tag date; choose `regress --baseline`
with an explicit run ID or full SHA for a meaningful gate.

## Validation of this update

The sandbox can compile source trees with its preinstalled toolchain but cannot
resolve package-index DNS and has only Python 3.13.5. Actual 4.2.0 and post-PR
#450 builds passed the small selected-workload smoke checks; the fully isolated
installer campaign recorded package-index failures as designed. No sandbox
smoke timings have been appended to the data repository. The full multi-Python
reference campaign belongs on the reference workstation.

## Publish historical rollups

Use the archived campaign as the unit of reporting (no mixing unrelated runs):

```bash
python -m lpbench campaigns
python -m lpbench rollup
# Regenerate all archived reports and the parent README overview:
python -m lpbench rollup --all --publish --update-readme
# Specify a stable comparison baseline for the published report:
python -m lpbench rollup --campaign d20fa9d2fd6b4deb98549bbd4e44ba35 \
    --baseline 958d4a8dfa242f6c1d601bade6d493f9f466a518 --publish
```

`rollup` defaults to the most recently created archived manifest; `--campaign`
selects an exact archived campaign. `--plan` is available for local in-progress
reports (not publication). Default output is `results/rollup/<campaign-id>`;
`--publish` instead writes under the data submodule's `reports/<campaign-id>`.
It never commits or pushes. Inspect generated files before publishing, since
failure diagnostics may contain local paths. Git tracks the raw records and
manifest as authority; reports are reproducible derived outputs. The report
records the manifest hash and exact run IDs and references.

Outputs:

* `README.md`: coverage, cohort definition, charts, historical tables.
* `rollup.csv`: one row per planned cell and fixed cohort, with completeness,
  backend, timers, and baseline-relative metrics.
* `cases.csv`: all planned case/cell observations, statuses, timings and reasons.
* `summary.json`: report schema, provenance, raw-run references and all rows.
* `slowdown.svg` and `profiled-speedup.svg`: plots without a plotting dependency.
  Separate plots are generated for distinct requested backend/wrap/TSC policies.
* `cases/`: individual workload slowdown and additional ns/unit plots.

The primary cohort uses the ten synchronous/async cases present in the plan (or
all planned cases if none of the core ten are present). Use repeated `--case`
for a different explicit primary cohort; all family-specific cohorts are always
included in CSV/JSON. Equal-weight geometric means use each case's median paired
ratio, not pooled samples or the ratio of summed runtimes. If any case in a fixed
cohort is missing, invalid, skipped, or has a different work/fixture signature,
the whole cell/cohort aggregate is absent. Failures remain visible in the CSV.
No changing complete-case denominator across versions. The primary plots mark
actual legacy versus monitoring backends. Cases with an unsupported Python
classifier stay not-selected; that is not proof the version cannot run.

Relative speedups use the geometric mean of matched baseline/current median
profiled runtimes (and separately control, normalized ratio and positive added
profiling time), with the same Python and requested policy, never pooled across
interpreter builds. `--baseline` accepts the exact manifest ref or revision;
without it, the earliest complete target per Python/policy/cohort is used. If
an explicit baseline is incomplete, the corresponding speedup is absent. A
build-toolchain mismatch suppresses relative speedups. Default backend and timer
changes are descriptive, not like-for-like regression tests. Strict regression
checks remain the job of `compare` and `regress`.

Review and publish from the parent checkout. Sync the branch before generating
shared reports to avoid stale global indexes from concurrent contributors.

```bash
python -m lpbench data init
python -m lpbench data publish --merge --pin  # raw records and manifests only
python -m lpbench rollup --all --publish --update-readme
python -m lpbench data publish --reports --pin
git add README.md docs/figures
git commit -m "Update benchmark data snapshot and figures"
git push
```

See [data repository workflow](data-workflow.md) for the policy and recovery
commands. Ordinary contributors should omit `--reports` and submit raw data PRs.
