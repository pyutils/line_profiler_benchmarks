# line_profiler_benchmarks

A standalone, versioned performance and regression suite for
[pyutils/line_profiler](https://github.com/pyutils/line_profiler).

The benchmark repository is intentionally independent of the profiler: benchmark
changes and profiler changes can be reviewed, measured, and versioned separately.
Each run records both the unprofiled control and the profiled workload, so it is
possible to distinguish a slower profiler from a slower machine or interpreter.
The initial 17 hot-path scenarios are inspired by PR #450; three additional
cases measure lifecycle and startup costs. These are **new** benchmark workloads,
not the author's original, unpublished harness.

<!-- lpbench:overview:begin -->

## Historical profiling performance

![Historical tight-loop overhead](docs/figures/historical-tight-loop.svg)

Additional nanoseconds per loop iteration, subtracting the unprofiled control. Lower is better. Open markers denote legacy tracing; filled markers denote monitoring. Missing measurements are not interpolated.

![Historical aggregate slowdown](docs/figures/historical-slowdown.svg)

Geometric mean of median paired runtime ratios over the fixed cohort: `tight_loop`, `many_calls`, `calls_unprofiled`.

Machine: `toothbrush`. Campaign: `50bfc28b99014236ae9c593734953532`. Policy: `auto / off / auto`.

Manifest SHA-256: `56d7056e321fceb4028b0518664f7dd42d7f160e801555c25d08bf13059fe3cd`.

[Full report, workload plots, and data](https://github.com/pyutils/line_profiler_benchmarks_data/tree/main/reports/50bfc28b99014236ae9c593734953532). Historical measurements are descriptive, not controlled cross-version regression gates. Regenerate with `python -m lpbench rollup --all --publish --update-readme`.

<!-- lpbench:overview:end -->

## Quick start

Clone the benchmark code and its pinned historical data snapshot:

```bash
git clone --recurse-submodules https://github.com/pyutils/line_profiler_benchmarks.git
cd line_profiler_benchmarks
```

For a development checkout, run `python -m lpbench data init` (attaches the
data checkout to `main` without discarding detached commits) and then
`python -m lpbench data sync` to fetch current data. A read-only recursive clone
can continue using its exact pinned snapshot.
The data repository is always mounted at
`submodules/line_profiler_benchmarks_data`; it is independent of the profiler
source and benchmark implementation. No ordinary command needs its path.

With Python 3.10+ and a released line_profiler:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e . line_profiler
lpbench list
lpbench run --machine "$(hostname -s)" --output results/current.json
lpbench report results/current.json
```

To test an already-installed local development build, skip the installation of
`line_profiler`; the runner uses the interpreter from which it was launched.
You may also run `python -m lpbench` from the checkout without installing this
package. The profiler must be installed in the selected interpreter. The suite
itself has no runtime dependencies outside the standard library.

`--machine` defaults to the hostname; choose a stable, shareable label. A run
includes hardware and interpreter metadata and may include local file paths in
failure diagnostics. Inspect JSON before publishing it.

## Benchmark a change against its parent

For the initial history, the known pre-PR and merged revisions are available in
line_profiler's Git history. Run this from this repository, with a sibling
`line_profiler` checkout. The campaign builds each selected commit in an isolated
venv, does not change the existing checkout, records full resolved hashes, and
prints a comparison for each configuration.

```bash
python -m lpbench campaign \
    --repo ../line_profiler \
    --ref 958d4a8dfa242f6c1d601bade6d493f9f466a518 \
    --ref 7f9e6a1e1325 \
    --python python3.13 \
    --machine "$(hostname -s)" \
    --with-cython \
    --record-history
```

Campaigns automatically use `uv` (if on PATH) to create and populate each
environment without requiring `ensurepip`. Otherwise they use `venv` and pip.
Both installers target the exact requested Python and isolated environment.
Use `--installer uv` or `--installer pip` to select explicitly. The pip path
requires working `ensurepip`. Campaigns need package index access (or a
configured local wheelhouse). Use trusted revisions: building
and executing Python extensions executes the selected source. A local compiler
and the selected interpreter's development headers are required. Toolchain
versions are pinned by default and can be overridden (`--cython-version`,
`--setuptools-version`, `--wheel-version`); use the same toolchain for each ref.

To compare an arbitrary PR or release instead, use `--ref <known-good> --ref
<candidate>`; every ref is resolved to an exact commit before building. With a
working sibling checkout, this shell fragment measures its parent and HEAD:

```bash
python -m lpbench campaign --repo ../line_profiler --ref HEAD~1 --ref HEAD \
    --python python3.13 --with-cython --record-history
```

Use multiple options to request a matrix, e.g. `--python python3.11 --python
python3.13 --wrap off --wrap on --tsc auto --tsc off`. `--backend auto` is the
normal selection (legacy on Python <3.12, monitoring on Python >=3.12). To test
both on newer versions use `--backend legacy --backend monitoring`. Do not
request monitoring on Python 3.11 or earlier. `wrap=on` measures cooperation with
a real, no-op external tracer on both the control and profiled sides.

For a quick smoke run select a few cases and reduce scale:

```bash
python -m lpbench run --case tight_loop --case generators --case async_calls \
    --samples 3 --warmups 1 --scale 0.1 --output results/smoke.json
```

To enable the Cython workloads outside of `campaign`, install the optional
fixture in the **same** interpreter used for measurement:

```bash
python -m pip install ./cython_fixture
```

Cython workloads are skipped explicitly when the fixture is unavailable or
Cython line tracing is unsupported (Python 3.12). Native recursion and
concurrent profiling correctness limitations are not masked.

## Build a historical baseline across releases and Python versions

Install the interpreters once (uv is preferred; the harness never silently
changes or downloads a selected interpreter):

```bash
uv python install 3.10 3.11 3.12 3.13 3.14
git -C ../line_profiler fetch --tags
python -m lpbench historical --ref 958d4a8dfa242f6c1d601bade6d493f9f466a518 --plan-only
python -m lpbench matrix
python -m lpbench historical --resume
```

The default historical campaign chooses the newest stable patch tag in each
major/minor series starting at 4.1.0, plus the current checked-out profiler
HEAD. The extra explicit ref above captures the pre-PR #450 revision. Git tags
are sorted numerically, not lexicographically. The planner freezes the full
commit hashes, exact interpreters, host metadata, workloads and build pins in
`results/historical/plan.json`. It selects Python minors listed in each
release's classifiers; an unlisted pair is a gap, **not** proof it cannot run.
The initial 4.1+ scope is intentional: earlier releases may require older
Cython/setuptools or additional build dependencies. Choose another `--plan`
when changing selection or toolchain; use `--since`, `--through`, `--all-releases`,
`--no-head`, `--python`, and `--allow-undeclared-python` to control selection.

`historical` measures the complete suite by default, builds from the exact Git
source revision, and records raw measurements and a portable campaign manifest
in the data submodule. Each cell has its own build environment and local log.
A failed build does not abort the remaining cells. A measurement with a failed
correctness oracle is preserved, not credited as fast. The command exits
nonzero if any selected cell fails. Completed cells are never rerun on resume;
use `--resume --retry-failed` to retry cells that produced no measurement after
fixing an environmental problem. A new plan is needed to change pinned
settings. Run only one writer per plan. For an inexpensive smoke plan:

```bash
python -m lpbench historical --python 3.13 --since 4.2.0 --through 4.2.0 \
    --case tight_loop --case generators --no-cython \
    --scale 0.01 --samples 3 --warmups 1 --no-record-history \
    --plan results/historical-smoke/plan.json
```

Inspect ratios, raw runtimes or added time; L/M indicate the actual legacy or
monitoring backend, even when the requested backend was auto:

```bash
python -m lpbench matrix --case tight_loop --case many_calls
python -m lpbench matrix --case tight_loop --metric added
python -m lpbench matrix --all-cases --csv results/historical.csv
python -m lpbench campaigns
```

Use `matrix --campaign <full-id-from-campaigns>` to read a published manifest
without the original local plan. Cross-Python and cross-backend comparisons are
**descriptive**, not regression gates. See [historical campaigns](docs/historical-campaigns.md).

## Optional benchmark suites

Run `python -m lpbench list --suites` to discover independently selectable
reference, standard, scaling, memory, API, applications, stress, and full
suites. For example, `python -m lpbench run --suite scaling` measures only
scaling cases. Contributors can run just one workload or combine suites;
`python -m lpbench coverage --publish` shows which workloads and platforms
have measurements. The original historical cohorts are unchanged.
See [expanded suites and partial contributor statistics](docs/expanded-suites.md).

## Keep history and detect regressions

```bash
# Append immutable, raw JSON to the data submodule.
python -m lpbench record results/current.json
python -m lpbench history
python -m lpbench trend tight_loop

# Against a specific known-good run (paths are reported by `history`).
python -m lpbench compare BASELINE.json CANDIDATE.json --fail-on-regression

# Against the latest earlier compatible record for a different revision.
python -m lpbench regress results/current.json --fail-on-regression
# Explicit historical reference (full run ID, commit SHA, or recorded ref label):
python -m lpbench regress results/current.json --baseline BASELINE_RUN_ID --fail-on-regression
```

`run` returns 1 if a workload errors or hit counts disagree, but still writes a
record. `compare --fail-on-regression` returns 1 for regressions, correctness
regressions, or incomplete comparisons; invalid input/incompatible runs return 2.
An `investigate` result means raw and normalized timing disagree or only one
metric exceeds the noise threshold. It is not a pass or a proven regression.
Use a pinned known-good baseline for release acceptance (latest measurements
can miss slow cumulative degradation or select a backfilled older release).
The history lookup orders by measurement time, not release ancestry. Prefer
an exact run ID for gating. Commit measured JSON files and campaign manifests,
not generated temporary environments or binaries. Review records before pushing
publicly. The default history writer attaches a detached data checkout to `main`
when safe, without fetching; an intentional contribution branch is preserved.

```bash
python -m lpbench data init
python -m lpbench data status
python -m lpbench data size
python -m lpbench data validate

# Commit and push only raw runs and campaign manifests; stage the parent pin
# only after the canonical data repository accepts the push.
python -m lpbench data publish --merge --pin
# Commit the parent snapshot with the usual Git workflow when ready.
git commit -m "Update benchmark data snapshot"
git push
```

`--merge` permits an ordinary merge of divergent data branches; conflicts stop
for review. The default without `--merge` is fast-forward only. `--reports`
explicitly includes generated reports and the data README. The data commands
never force-push, reset, rebase, or commit the parent repository. See
[data repository workflow](docs/data-workflow.md) for ordinary Git commands,
merge policy, contributor PR validation, and storage decisions.

## Measurement model

For each case, in its own subprocess, run fixed work with and without profiling.
Registration and setup happen before the timed interval unless setup is the
workload under test. Pair samples in alternating order to mitigate drift, with
warmups discarded. Preserve every measured pair in integer nanoseconds. For
line-count workloads independently check a known source line's execution count
from `LineProfiler.get_stats()` for **every** warmup and sample. Failed or missing
observations are never included in performance aggregates. Startup workloads time
fresh interpreter subprocesses, not a cached import; `first_profiler` compares
import+construction against import only. These timings include process startup
and are noisy on shared hosts.

* **Control:** wall-clock elapsed time without profiling, with the same external
  tracer if enabled.
* **Profiled:** wall-clock elapsed time with profiling enabled.
* **Ratio:** median of paired `profiled_ns / control_ns`; 1.0 is no slowdown.
* **Added time:** median of paired `profiled_ns - control_ns`.
* **Regression:** both raw profiled runtime and normalized ratio increase above
  the greater of the requested threshold (default 10%) and a simple MAD-based
  noise floor. This is a screening heuristic, not statistical proof.

A comparison requires matching workload fingerprint, machine label, interpreter
build, platform, CPU/affinity, build toolchain (when provided), backend, wrap/TSC
policy, sample counts, warmups and workload scale. It allows the actual selected
clock to change between revisions under the same policy. Run metadata explicitly
records that choice. Never mix aggregate PR claims, different machines, or
incompatible workload definitions to compute a regression. `--allow-incompatible`
prints exploratory comparisons but cannot pass a gated comparison.

See [architecture](docs/architecture.md), [data repository](https://github.com/pyutils/line_profiler_benchmarks_data),
[measurement protocol](docs/measurement-protocol.md), and
[initial validation](docs/initial-validation.md). The original author-reported
PR #450 aggregate numbers are preserved separately in `submodules/line_profiler_benchmarks_data/reported`.

## Aggregate historical results and publish plots

```bash
python -m lpbench rollup  # latest archived campaign, local output
python -m lpbench rollup --publish  # latest report in data submodule
python -m lpbench rollup --all --publish --update-readme  # all reports and overview figures
```

Reports contain fixed-cohort geometric means, family rollups, coverage,
matched baseline-relative speedups, CSV/JSON, aggregate SVG plots, and individual
workload slowdown and added-nanoseconds-per-unit plots. `--all` keeps campaigns
separate; `--update-readme` refreshes the generated overview section and copies
its figures into `docs/figures/` so GitHub can render them from this repository.
It also refreshes the data repository report index. By default the overview
chooses the broadest valid tight-loop matrix under the default tracing policy;
use `--readme-campaign ID` to pin a different source. No benchmark execution,
Git commit, or push is performed by rollup.
Pass `--campaign ID` and `--baseline REF` to pin the inputs. Missing or failed
cases suppress their cohort's aggregate instead of changing the denominator.
Review generated files before committing them to the data repository; `--publish`
only writes files locally. Publish selected derived artifacts with
`python -m lpbench data publish --reports --pin`, then commit its updated
pointer, `README.md`, and `docs/figures/` in the parent. See [historical campaigns](docs/historical-campaigns.md#publish-historical-rollups).

## Contributor measurements and cross-machine comparisons

Run an exact pair of revisions with the three long-lived reference workloads.
For example, the following reproduces the native Python 3.13.13 cohort in the
existing toothbrush campaign. From this repository, with a sibling
`line_profiler` clone:

```bash
uv python install 3.13.13
python -m lpbench historical --refs-only \
    --ref 958d4a8dfa242f6c1d601bade6d493f9f466a518 \
    --ref 7f9e6a1e1325e4450ffdedeb10cb2afb5f5aade0 \
    --python 3.13.13 --no-cython \
    --case tight_loop --case many_calls --case calls_unprofiled \
    --plan results/contributor/plan.json
```

Use a stable, unique, shareable `--machine` label (default: hostname). For a
Docker reference comparison, use `--docker --python 3.13` with the archived
base-image digest (`--docker-image 3.13=python@sha256:...`). Docker results are
Linux-container results, not native macOS/Windows measurements. Do not mix the
native and Docker suite fingerprints. See [contributor protocol](docs/contributors.md)
for the exact Docker image and data submission workflow.

Once contributor campaigns have been merged into the data archive:

```bash
python -m lpbench compare-machines \
    --baseline 958d4a8dfa242f6c1d601bade6d493f9f466a518 \
    --candidate 7f9e6a1e1325e4450ffdedeb10cb2afb5f5aade0 --publish
python -m lpbench rollup --all --publish --update-readme
```

This aggregates matched relative speedups, not raw elapsed times. The report
preserves platform strata, each machine's result, and the number of contributing
machines. A single-machine group is not a multi-machine result. Strict regression
gates still require a compatible individual environment.

## Long-range historical reference suite (Python 3.6+)

Use `historical --docker` to benchmark older releases without installing old
Python versions on the host. It runs the same three simple workload definitions
(`tight_loop`, `many_calls`, `calls_unprofiled`) using a Python 3.6-compatible
worker across every selected interpreter. Docker measurements have their own
suite fingerprint; do not combine them with the native 20-case campaign.

```bash
# Start with an actual old release and interpreter. No archive writes.
python -m lpbench historical --docker --python 3.6 \
    --since 3.0.0 --through 3.0.2 --no-head --no-record-history \
    --samples 3 --warmups 1 --scale 0.1 \
    --plan results/docker-smoke/plan.json

# Freeze the full reference matrix (Python 3.6 through 3.14).
python -m lpbench historical --docker --plan-only \
    --ref 958d4a8dfa242f6c1d601bade6d493f9f466a518
python -m lpbench historical --docker --resume

# Headline metric: additional nanoseconds per tight-loop iteration.
python -m lpbench matrix --plan results/historical-docker/plan.json \
    --case tight_loop --metric added-per-unit
```

See [Docker historical reference campaigns](docs/docker-history.md) for image
pins, build recipes, resume, failures, and report publication.
