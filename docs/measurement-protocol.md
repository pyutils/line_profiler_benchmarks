# Measurement protocol

## Reference lanes

Use one stable machine label for each actual host and interpreter build. Establish
baselines separately for Python 3.10/3.11 (legacy) and 3.12+ (monitoring), with
TSC and callback wrapping as explicit settings. Keep reference history pinned to
known-good commits; compare future PRs on the same machine and suite revision.
A shared GitHub runner or sandbox is useful for functional smoke runs, not a
release-quality regression gate.

Record both control and profiled elapsed times, not a single aggregate speedup.
An improvement that reduces callback overhead while losing events is invalid.
The marker-based check is a useful guard but does not validate every line or the
accuracy of every individual timing; use line_profiler's correctness suite too.
Concurrent worker cases intentionally start overlapping sessions using a barrier.
They can expose the preexisting interpreter-global monitoring / thread-local
manager mismatch in older profiler revisions. Do not remove these measurements
or mark them as performance wins. `cy_recursive` can expose missing recursive
Cython timings on the modern backend. An unsupported fixture is a skip; a
supported fixture with incorrect hits is a failure.

## Reliable measurements

Run on AC power, with stable CPU frequency/governor, fixed affinity if useful,
minimal load, and enough repetitions to assess variance. On Linux, for example:

```bash
taskset -c 2-9 python -m lpbench campaign --repo ../line_profiler \
  --ref HEAD~1 --ref HEAD --python python3.13 --with-cython \
  --samples 11 --warmups 3 --scale 2 --record-history
```

Choose CPU IDs available on your host. Use identical settings on both commits.
Inspect control drift and MAD; repeat a candidate and known-good run when a
threshold is crossed. The comparison heuristic requires agreement between raw
and normalized slowdown; it does not perform a formal significance test.
`--scale` controls work, not the number of measured samples. Startup cases
always run one fresh child per side of a pair. Lifecycle cases include activation
and teardown, and threading cases include thread-pool startup and teardown.

## Provenance

A run contains the exact campaign commit or an explicitly caller-supplied
revision, installed distribution version, timestamp, hardware/interpreter data,
benchmark content hash, requested and actual backend/timer, config, raw sample
pairs, line-hit checks, warnings and errors. The direct `run --revision` argument
is not independently verified against the installed source; prefer `campaign`
for release-quality data. Campaigns build selected revisions with a pinned
Cython/setuptools/wheel toolchain and record versions. OS compiler flags and
system library changes can still affect results; use a controlled environment.

The `sandbox-demo` records were produced in the assistant's shared Linux
container by building source trees from the supplied Git archive using the
same CPython 3.13.5, Cython 3.2.4, setuptools 82.0.1, and wheel 0.46.3. Those
records illustrate the data path, not an independent reproduction of the
PR author's benchmark ratios and not production performance baselines.

## CI policy

Hosted CI runs the harness's tests and a small real-profiler smoke workload.
A manually dispatched campaign uploads raw measurements and comparison logs;
it never commits history automatically or uses a hosted machine for performance
gating. Keep automated publishing under maintainer control. Do not run arbitrary
pull request code on a privileged/self-hosted runner.
