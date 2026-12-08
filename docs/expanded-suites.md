# Opt-in benchmark suites and contributor coverage

The existing `standard` (20 cases) and `reference` (three cases) protocols
remain unchanged. All new suites are opt-in. `--suite`, `--case` and `--family`
are additive selectors. With no selectors native campaigns run `standard`;
Docker campaigns continue to default to the three reference cases. Docker's
Python 3.6-compatible worker supports only reference cases. New suites require
native CPython 3.10 or newer. No measurement is required from every contributor.

```bash
python -m lpbench list --suites
python -m lpbench run --suite applications --samples 3 --warmups 1
python -m lpbench historical --refs-only --ref v5.1.0 --ref HEAD \
    --python 3.13 --suite scaling --no-cython \
    --plan results/scaling/plan.json --plan-only
python -m lpbench historical --plan results/scaling/plan.json --resume
```

Use exact full commit IDs for coordinated cross-machine studies. Select cases
with `--case registered_1000 --case selective_10` or repeat `--suite` to combine
suites. For a quick development smoke, decrease `--samples`, `--warmups` and
`--scale`; do not pool that data with full-size measurements. `--suite smoke`
is the three-case reference selection; it does not change sampling defaults.
The `full` suite deliberately includes every case and can be expensive. The
largest active-function and dense/sparse cases may expose severe scaling issues;
`--timeout` bounds each case subprocess and failures are retained.

## Workload definitions and metrics

* Scaling: four fixed sizes (10, 100, 1,000, 10,000) for registered functions,
  active functions, and dense/sparse executable lines. Registration is outside
  the timer except explicit registration/API cases. Registered-only workloads
  use a fixed call count; active and dense/sparse use approximately fixed
  total work at scale 1. The case name encodes size and the record's `units`
  encodes actual repetitions. Selectivity uses the same deterministic 100-call
  schedule in both arms with 0, 1, 10, 50 or 100 percent profiled calls.
* Memory: 1,000/10,000 functions registered, observed or observed over five
  sessions. Each arm is a fresh subprocess on native Linux. Measure current
  RSS via `/proc/self/statm` and lifetime peak RSS via `getrusage`, before and
  after the operation; compare growth against a matched control. The final RSS
  is sampled after correctness validation and profiler destruction, and is
  diagnostic only (stats extraction and allocator retention can affect it).
  Neither RSS nor its difference is a direct allocation count or proof of a
  leak. Memory sizes are fixed independently of `--scale`. Unsupported hosts
  and external tracer wrapping are explicitly skipped.
* API: registration, extraction, dumping/loading, formatting and merging
  stats. Inputs prepared before timing, check returned results after timing;
  the control is a no-op, so report operation latency, not slowdown. The
  global disabled decorator case instead compares ordinary execution of
  identically behaving functions (timing metric).
* Applications: deterministic stdlib JSON transformation, graph traversal,
  method dispatch and numerical loop pipelines. No extra dependencies.
* Stress: caught and propagating exceptions, dynamically compiled code and
  nested independent profilers. Validate line hit counts outside the measured
  interval. Existing thread stress cases are still available in `standard`.

The `case_id` identifies the new measurement protocol for each added workload.
It is independent of which cases are selected; changes to the extension worker
or catalog conservatively invalidate extension fingerprints. The native
`suite_id` and Docker fingerprint remain the original values. A frozen plan
contains extension IDs; resume refuses changed definitions. Old raw records
and manifests do not need migration.

## Partial submissions and statistics

```bash
python -m lpbench coverage --publish
python -m lpbench coverage --suite scaling --baseline FULL_BASE_SHA \
    --candidate FULL_CANDIDATE_SHA --publish
python -m lpbench rollup --all --publish --update-readme
```

`coverage` enumerates observed machine labels, valid labels, exact revision,
Python patch, OS, architecture, execution protocol, work size and instrumentation
policy, including failed/skipped observations. Unmeasured cases appear as zero
coverage in the report, not as failures. A comparison pairs only observations
from the same campaign and environment, with the same case definition, work
size and build toolchain. An incomplete submission can contribute to a single
case even if it cannot contribute to a complete fixed cohort. Standalone
`compare-machines` still requires the entire requested fixed cohort.

For each workload/protocol, repeat campaigns from a stable machine label are
reduced to one median. Timing and API speedups are geometric means across
machine medians; memory uses the median signed reduction in additional bytes.
Results include OS/architecture strata, number of machine labels, range,
median and quartiles when at least four labels contributed. No raw timings are
pooled; missing cases are never imputed. Separate Python patch versions, backend
policies, native/Docker protocols, fingerprints and Docker base images remain
separate. A machine label with conflicting environments/toolchains in a group
is excluded from that group's aggregate. A single host is not cross-machine
evidence; labels are not verified independent hardware, and the observed
ranges/quartiles are descriptive, not population confidence intervals.

Report CSV/JSON preserves protocol groups and exclusions. Scaling curves plot
ratios versus case size; per-case API and RSS plots use their own units, not
slowdown ratios. `rollup --all --publish` also refreshes archive-wide coverage;
`--update-readme` links it from the data repository's index. A specific
baseline/candidate study is generated explicitly with `coverage`, and is never
silently combined with a different revision pair. Only generated files change;
review/commit the data submodule, then update the parent pointer.
