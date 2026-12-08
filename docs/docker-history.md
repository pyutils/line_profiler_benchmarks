# Docker historical reference campaigns

The controller still runs on Python 3.10+. Only the small standalone worker
needs to run on the historical interpreter. Python **3.6** is the minimum
historical interpreter; the default release-tag range begins at line_profiler
3.0.0 (selected tags start at the latest patch in the 3.0 series). Python
versions below 3.6 and profiler releases before 3.0 are not part of the default
support target. A version's classifiers guide selection, not a build guarantee.

## Fixed reference cohort

The Docker runner stages the exact existing workload functions and work sizes
from `lpbench/workloads.py`. It does not import modern harness modules inside
old interpreters. The three-case cohort is deliberately small:

| Case | Unit | Measures |
|---|---|---|
| `tight_loop` | loop iteration | Fundamental line-event overhead |
| `many_calls` | profiled function call | Short-call overhead |
| `calls_unprofiled` | profiled caller invocation (100 unprofiled loop iterations) | Collateral tracing overhead |

The worker checks the expected hit count in every profiled sample and warmup.
Control and profiled timings are alternated within each pair. Python 3.6 lacks
`perf_counter_ns`; all Docker workers use `perf_counter` converted to integer
nanoseconds, with a separate protocol fingerprint. `added_ns_per_unit` is the
median paired additional runtime divided by the fixed work count. It is not
necessarily the profiler's exclusive callback time. Negative added time is
retained, not clamped. Raw JSON and reports are never combined with a native
campaign as if they shared the same protocol or environment.

## Requirements and first smoke test

Run from the benchmark repository, with Docker Engine available on the host,
line_profiler Git tags in the sibling checkout, and an initialized benchmark
data submodule. Registry and package-index access are needed for image pulls
and builds. No obsolete Debian apt repositories are contacted by the supplied
Dockerfile. The default images are full official Python images, not slim images,
so a native compiler should already be available. EOL images are intentionally
used only for benchmarking, not for running production services.

```bash
docker info
git -C ../line_profiler fetch --tags
python -m lpbench historical --docker --python 3.6 \
    --since 3.0.0 --through 3.0.2 --no-head --no-record-history \
    --samples 3 --warmups 1 --scale 0.1 \
    --plan results/docker-smoke/plan.json
python -m lpbench matrix --plan results/docker-smoke/plan.json --all-cases
```

This exercises the old CMake/scikit-build source build as well as the worker.
A smoke campaign is not a reference measurement. If the build fails, inspect
`results/docker-smoke/cells/<campaign-id>/<cell-id>/attempt-*/campaign.log`.
Resume the same plan with `--retry-failed` to retry a failed build if its frozen
recipe and environment remain valid; otherwise use a new plan. Case-level
correctness failures are preserved as measurements, not silently retried.

## Full reference campaign

```bash
python -m lpbench historical --docker --plan-only \
    --ref 958d4a8dfa242f6c1d601bade6d493f9f466a518
python -m lpbench historical --docker --resume
python -m lpbench historical --docker --resume --retry-failed
```

The default Docker plan lives at `results/historical-docker/plan.json`, separate
from the native plan. `--python 3.6 --python 3.10` selects a smaller matrix;
`--case tight_loop` selects only the headline case. Repeat `--backend` or `--tsc`
to select policies. Callback wrapping and the other seventeen workloads are
not part of this historical worker. `--backend legacy --tsc off` provides a
fixed instrumentation/clock policy, where the release supports it. The default
policy is auto backend and auto timer, so changes to default behavior remain
visible. Use distinct plan paths for distinct campaigns. CPU affinity can be
pinned with `--docker-cpuset`, choosing a CPU allowed by the host's cgroup.

## Reproducibility and provenance

Each plan freezes the exact source commit, registry image digest and local
platform-specific image ID, interpreter/build information, case fingerprint,
Dockerfile digest, requested policy, and per-cell build recipe. Source is
exported with `git archive`, never taken from the dirty working directory.
Older build systems use compatible pip/setuptools/Cython/scikit-build pins;
modern ones use the appropriate Cython 3 recipe. The complete `pip freeze --all`
output and resulting image ID are recorded in the measurement. Docker images
are reusable through Docker's local build cache. The installed distribution
under test is excluded from toolchain compatibility comparisons, but all other
resolved packages are included.

Images default to 3.6.15-buster, 3.7.17-bullseye, 3.8.20-bookworm,
3.9.25-bookworm, and the 3.10-3.14 bookworm series. If an older image tag is
unavailable, supply an alternate registry image with the correct Python minor:

```bash
python -m lpbench historical --docker --python 3.6 \
    --docker-image 3.6=python:3.6.15-buster --plan-only \
    --plan results/docker-alternate/plan.json
```

A tag is resolved before the plan is saved; resuming rechecks the pinned digest,
image ID and environment. If the local tag moves, the plan does not follow it.
Dependencies of the explicitly pinned build tools and release runtime
requirements are resolved during the build and recorded, not locked in advance
by hashes. Thus an independent rebuild may resolve different transitive
packages; the full installed package inventory exposes this difference. Preserve
important built images using `docker save` in a separate artifact store if exact
future image replay is required. Do not commit image archives to the data repo.
Docker does not make the host CPU, kernel, governor, scheduling or competing
processes reproducible. Keep these stable and use the same reference machine.
Run trusted source revisions only; a build executes that source. Measurement
containers have no network, host directory mounts, or Docker socket.

## Reports and publication

```bash
python -m lpbench matrix --plan results/historical-docker/plan.json \
    --case tight_loop --metric added-per-unit
python -m lpbench matrix --plan results/historical-docker/plan.json \
    --all-cases --csv results/docker-reference.csv
python -m lpbench rollup --plan results/historical-docker/plan.json
python -m lpbench campaigns
# Use the specific archived campaign ID from the preceding command:
# python -m lpbench rollup --campaign ID --case tight_loop --publish
```

The existing rollup writes Markdown, CSV, JSON and SVG. By default its primary
cohort contains the three cases; `--case tight_loop` makes the headline chart
just the tight loop. `cases.csv` includes the additional nanoseconds per unit.
Relative speedups are suppressed if the matched toolchains differ, and invalid
cases, failed cells, and unsupported combinations remain visible. Publish the
raw records and manifest and generated reports using the usual data-submodule
workflow documented in [historical campaigns](historical-campaigns.md).

## Validation status

The controller tests use mocked Docker calls to check pinned image metadata,
worker staging, recipe selection, timeout cleanup, plan/resume, archiving and
rollup integration. The worker and staged kernels parse using Python 3.6 grammar.
All three workloads passed hit-count checks using an actual local source build
of line_profiler 4.2.0 on CPython 3.13.5. The development sandbox has no Docker
Engine, so the old image pulls, old build recipes, and the complete matrix still
need an end-to-end smoke test on the benchmark host. No test timings were added
to the reference data repository.
