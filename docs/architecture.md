# Architecture

The suite uses a small CLI and a file format rather than coupling the profiler to
a particular benchmarking service. Separate the stable workload contract from
execution, measurement storage, and interpretation.

```
workloads.py  --> worker.py --> raw paired run JSON
                  ^                    |
                  |                    v
          cli.py: campaign       results.py --> compare / report / trend
                  |                    |
        exact commit + venv      history/runs/<machine>/...
```

* `workloads.py`: case definitions and work preparation, deterministic line-hit
  oracles. Fixed workload sizes, independent of the profiler version.
* `worker.py`: subprocess entry point, control/profile pairs, tracer wrapping,
  runtime verification, timing and error collection. Fresh processes prevent
  instrumentation, caches, and timer state leaking between cases.
* `cli.py`: environment selection, process isolation, provenance, git worktrees,
  reporting and commands. The parent retains partial case failures and exits
  nonzero after saving the measurement.
* `results.py`: versioned JSON validation, summary statistics, compatibility
  checks, regression classification, append-only archive.
* `cython_fixture/`: optional independently built fixture. The wheel includes the
  `.pyx` file so line_profiler can resolve source locations.
* `history/`: committed observations and separately attributed external reports.
* `tests/`: harness tests. GitHub Actions also runs an actual profiler smoke test.

No timing daemon, database, or web dashboard is required. History is portable
JSON; downstream analysis tools can build plots or dashboards from the records.

## Extending the suite

Add a `Case` with a stable name, family, workload units and explanation. Implement
both control and profiled execution in `prepare`, including an oracle for line
hits where profiling is expected. Keep setup identical where practical. Add a
unit or integration check. Changes to workload or worker source change the suite
fingerprint automatically, so rerun the known-good revision before comparing a
new workload version. Never alter old records to make them appear compatible.

The next useful additions are a deterministic timing-oracle workload, a
Cython-version matrix, repeated campaigns on a dedicated host, and optional
plotting/export. Avoid building a separate generic benchmark framework before
these concrete consumers justify it.
