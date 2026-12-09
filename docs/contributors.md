# Contributor benchmark protocol

The profiler source, measurement harness, and raw data are separate repositories.
The benchmark repository pins the data repository at
`submodules/line_profiler_benchmarks_data/`. Use the same benchmark suite revision
and a common **exact baseline and candidate** to make a useful contribution.

## Native comparisons

From a recursive clone of `line_profiler_benchmarks` with a sibling checkout of
`line_profiler`, install CPython 3.13.13, then run:

```bash
uv python install 3.13.13
python -m lpbench historical --refs-only \
    --ref 958d4a8dfa242f6c1d601bade6d493f9f466a518 \
    --ref 7f9e6a1e1325e4450ffdedeb10cb2afb5f5aade0 \
    --python 3.13.13 --no-cython \
    --case tight_loop --case many_calls --case calls_unprofiled \
    --plan results/contributor/plan.json
```

The exact Python patch matches the archived native toothbrush campaign. These
revisions are examples (immediately before and after PR #450); for a new study,
maintainers should publish the exact revision pair, Python patch, suite commit,
and options to use. The historical planner archives the manifest and raw runs;
`--refs-only` excludes release discovery and implicit HEAD. Resume using
`historical --plan results/contributor/plan.json --resume`.

Use native builds to study Windows, macOS, and Linux separately. Python and
extension build prerequisites vary by operating system. These workflows have
not been tested on native Windows/macOS by this change.

## Docker comparisons

To match the existing Python 3.13 Docker reference campaign, use:

```bash
python -m lpbench historical --docker --refs-only \
    --ref 958d4a8dfa242f6c1d601bade6d493f9f466a518 \
    --ref 7f9e6a1e1325e4450ffdedeb10cb2afb5f5aade0 \
    --python 3.13 \
    --docker-image 3.13=python@sha256:24350ce1cdf71fde4eb3d42047cb2e822b461d9ec32308138e0fec7d450c4135 \
    --plan results/contributor-docker/plan.json
```

This pins the digest from the archived manifest; the planner verifies the
actual image and interpreter. A Linux container on a Windows or macOS host is
not a native Windows or macOS benchmark. Do not relabel container OS metadata.
Avoid emulated architecture comparisons when evaluating hardware performance.

## Machine labels, collection, and submissions

Run `python -m lpbench data init` for a normal branch-based data checkout.
Maintainers can use `data publish --merge --pin`; contributors should switch to
an ordinary contribution branch inside the data repository, use Git to commit
and push to their fork, and open a data PR. Benchmark writes preserve an
explicitly selected branch. Validate before submitting with
`python -m lpbench data validate --base origin/main` (use your actual upstream
base if working from a fork). See [data workflow](data-workflow.md).

* Use a stable, unique label for a configured host (`--machine`, defaults to
  hostname). Do not use the same label for unrelated machines. Do not claim
  different OS configurations of the same physical host are independent samples.
* Minimize other CPU activity, keep power/governor and affinity consistent within
  a pair, and document any relevant machine changes. Prefer a consistent power
  profile and stable thermal conditions over a single noisy measurement.
* Use the same suite, options, work size, and sample count. The default here
  is seven pairs and two warmups. Repeat campaigns if needed; never edit raw
  measurements to hide inconvenient results.
* Review the campaign manifest and run JSON before publishing; machine labels,
  hardware metadata, paths, and diagnostics may be public. Only benchmark trusted
  source revisions: building/running them executes their code.
* Submit the new `runs/` and `campaigns/` records in a PR to the **data** repository
  (fork it if needed). Do not commit generated reports in ordinary contributor
  submissions, or edit other contributors' records. Maintainers review the data
  PR, update the parent submodule pointer, and regenerate reports. No need to
  modify the benchmark implementation or upload binaries or environments.

## Interpretation and aggregation

```bash
python -m lpbench compare-machines \
    --baseline 958d4a8dfa242f6c1d601bade6d493f9f466a518 \
    --candidate 7f9e6a1e1325e4450ffdedeb10cb2afb5f5aade0 --publish
python -m lpbench rollup --all --publish --update-readme
```

The comparison uses archived campaigns only. Both revisions must occur in the
same campaign, with the same interpreter/environment, requested instrumentation
policy, fixed case signatures, work size and build toolchain. A whole cohort is
excluded if a case is missing or fails correctness. Exact Git commit IDs are
required; a mutable label such as HEAD cannot accidentally match different
commits. The default fixed cohort consists of `tight_loop`, `many_calls`, and
`calls_unprofiled`; repeat `--case` to choose another explicitly fixed cohort.

For each case, compute the ratio of baseline to candidate profiled medians, and
separately the ratio of their median paired slowdowns and control medians.
Geometric means give each case equal weight. Then take the median of repeat
campaign speedups per machine, followed by an equal-machine geometric mean.
Repeated submissions cannot inflate a machine's weight. Ambiguous reuse of a
machine label across environment/toolchain configurations in a protocol group
is excluded and explained. A changed machine should be measured as a separate
study/configuration, not merged with its prior data as if unchanged.

Group by suite fingerprint, native/Docker execution, exact Python version, GIL
build, requested backend/wrap/TSC, actual backend transition, scale, sample and
warmup count, workload signatures, and Docker base digest/recipe fingerprint.
Report overall and OS/architecture strata separately, including machine count,
min/max profiled speedup, individual machine results, and raw pair provenance.
Timer changes within an automatic policy are reported per case. Compiler builds
may differ across platforms; toolchains must match within each pair. These
are descriptive observations across contributed configurations, not a population
estimate. A group containing only one host is not cross-machine evidence.

Absolute timings and added nanoseconds per work unit are valuable per-machine
metrics, but do not average them as though machines were interchangeable.
Control speedups and raw-sample dispersion help identify environmental drift.
A favorable cross-machine mean must not hide an individual platform regression.
Strict `compare` / `regress` remain within-environment screening tools; the
cross-machine command never issues a regression pass/fail judgment.

`--publish` writes local derived reports under `reports/comparisons/` in the data
repository, with a report index, Markdown, platform/pair CSV and JSON. It does
not commit, push, download, or remeasure. After reviewing the data, regenerate
all per-campaign reports and the README overview. The overview is deliberately
one identified historical campaign, not a pooled curve across incompatible
machines. Pin it with `--readme-campaign` if needed.

## Partial suite contributions

Contributors need not run the complete matrix. See [expanded suites](expanded-suites.md)
for `--suite`, `--case`, archive coverage, and per-case matched studies. Choose
unique stable machine labels, the same immutable revision pair and the same
measurement protocol. Unmeasured workloads do not count as failures.
