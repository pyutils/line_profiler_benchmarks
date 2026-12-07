# Initial validation

Source: the user-supplied archive `line_profiler-source-2026-12-07T155119-5-7f9e6a1e1325.tar.gz`.
The archive contained the complete Git object database and the merged PR #450.
Built the two exact source trees using `git archive`, local wheel builds with
`pip wheel --no-build-isolation --no-deps --no-index`, and separate installation
prefixes. Installed the same independently compiled Cython fixture for both.

| Revision | Status |
| --- | --- |
| `958d4a8dfa242f6c1d601bade6d493f9f466a518` (merge first parent) | 16/20 valid; 4 errors |
| `7f9e6a1e1325e4450ffdedeb10cb2afb5f5aade0` (merge commit) | 16/20 valid; 4 errors |

Python 3.13.5, monitoring backend, wrap off, TSC auto, 5 measured pairs and 1
warmup, workload scale 0.5. The four overlapping-thread cases raised
`ValueError: tool 2 is not in use` on both versions, during deregistration of
monitoring callbacks. This reproduces the preexisting issue discussed in
[PR #450](https://github.com/pyutils/line_profiler/pull/450#issuecomment-7447041284).
The records include the errors and `regress --fail-on-regression` correctly
returns 1 for the incomplete comparison. See `initial-comparison.txt` for the
raw summary; the shared sandbox has substantial control drift and variance.
Do not interpret its timings as reliable release-level performance estimates.

Additional smoke checks on the merged revision:

* Legacy backend (Python 3.13.5): `tight_loop`, `threads_8`, and
  `threads_distinct` passed line-count checks. `cy_recursive` produced zero
  marked hits, and was flagged invalid; legacy tracing of the Cython fixture
  on this interpreter was not established. No conclusion about a regression
  follows from this single-revision check.
* Monitoring backend, wrapping a real external callback: `many_calls` and
  `async_calls` passed.
* Eight unit tests passed. `run`, `report`, `record`, `history`, `trend`,
  `compare`, and `regress` were exercised with real data.
* The `campaign` orchestration, GitHub Actions workflows and other Python/OS
  combinations have not been executed end to end. The seed runs used the
  manual offline builds described above, not the network-dependent campaign
  command. Validate those combinations on the intended benchmark host.
