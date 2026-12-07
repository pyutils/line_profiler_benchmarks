# line-profiler-benchmarks

A standalone, versioned performance and regression suite for
[pyutils/line_profiler](https://github.com/pyutils/line_profiler).

The benchmark repository is intentionally independent of the profiler: benchmark
changes and profiler changes can be reviewed, measured, and versioned separately.
Each run records both the unprofiled control and the profiled workload, so it is
possible to distinguish a slower profiler from a slower machine or interpreter.
The initial 17 hot-path scenarios are inspired by PR #450; three additional
cases measure lifecycle and startup costs. These are **new** benchmark workloads,
not the author's original, unpublished harness.

## Quick start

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

## Keep history and detect regressions

```bash
# Append immutable, raw JSON to the repository's tracked history.
python -m lpbench record results/current.json
python -m lpbench history
python -m lpbench trend tight_loop

# Against a specific known-good run (paths are reported by `history`).
python -m lpbench compare BASELINE.json CANDIDATE.json --fail-on-regression

# Against the latest earlier compatible record for a different revision.
python -m lpbench regress results/current.json --fail-on-regression
```

`run` returns 1 if a workload errors or hit counts disagree, but still writes a
record. `compare --fail-on-regression` returns 1 for regressions, correctness
regressions, or incomplete comparisons; invalid input/incompatible runs return 2.
An `investigate` result means raw and normalized timing disagree or only one
metric exceeds the noise threshold. It is not a pass or a proven regression.
Use a pinned known-good baseline for release acceptance (latest historical
comparisons can miss slow cumulative degradation). Commit measured JSON files,
not generated temporary environments or binaries:

```bash
git add history/runs
git commit -m "Record line_profiler benchmark campaign"
```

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

See [architecture](docs/architecture.md), [history](history/README.md),
[measurement protocol](docs/measurement-protocol.md), and
[initial validation](docs/initial-validation.md). The original author-reported
PR #450 aggregate numbers are preserved separately in `history/reported`.
