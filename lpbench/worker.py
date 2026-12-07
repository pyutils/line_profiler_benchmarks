"""Run one workload in a fresh interpreter; internal subprocess protocol."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import gc
import importlib.util
import json
import sys
import threading
import time
import warnings

from .workloads import CASES, check_hits, prepare


@contextmanager
def external_tracer(legacy, enabled):
    if not enabled:
        yield
        return
    if legacy:
        previous = sys.gettrace()
        previous_threads = threading.gettrace()
        def trace(frame, event, arg):
            return trace
        sys.settrace(trace)
        threading.settrace(trace)
        try:
            yield
        finally:
            sys.settrace(previous)
            threading.settrace(previous_threads)
    else:
        mon = sys.monitoring
        tool = mon.PROFILER_ID
        if mon.get_tool(tool) is not None:
            raise RuntimeError('monitoring tool already claimed in isolated worker')
        mon.use_tool_id(tool, 'lpbench.external')
        mon.register_callback(tool, mon.events.LINE, lambda *args: None)
        mon.set_events(tool, mon.events.LINE)
        try:
            yield
        finally:
            if mon.get_tool(tool) is not None:
                mon.set_events(tool, 0)
                mon.register_callback(tool, mon.events.LINE, None)
                mon.free_tool_id(tool)


def execute(args):
    from line_profiler import _line_profiler as ext
    from line_profiler import _diagnostics as diag
    case = CASES[args.case]
    n = max(1, round(case.units * args.scale)) if case.family != 'startup' else 1
    legacy = bool(diag.USE_LEGACY_TRACE)
    timer = getattr(ext, '_tsc_status', lambda: 'not implemented')()
    result = {'name': case.name, 'family': case.family, 'units': n,
              'status': 'ok', 'timer': timer, 'backend': 'legacy' if legacy else 'monitoring',
              'pairs': [], 'checks': [], 'warnings': []}
    if case.optional and (importlib.util.find_spec('lpbench_cython') is None
                          or sys.version_info[:2] == (3, 12)):
        return {**result, 'status': 'skipped', 'reason': 'Cython fixture not installed or line tracing unsupported on Python 3.12'}
    if case.family == 'startup' and args.wrap:
        return {**result, 'status': 'skipped', 'reason': 'startup cases do not wrap callbacks'}
    if case.optional:
        from lpbench_cython import kernels
        from importlib.metadata import version
        result['fixture_version'] = version('lpbench-cython')
        # Wheel content fingerprint (not used for cross-revision matching on different Python builds).
        import hashlib
        from pathlib import Path
        result['fixture_source_sha256'] = hashlib.sha256(Path(kernels.__file__).with_name('kernels.pyx').read_bytes()).hexdigest()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        for i in range(args.warmups + args.samples):
            pair = {}
            checks = []
            order = (False, True) if i % 2 == 0 else (True, False)
            for enabled in order:
                gc.collect()
                # Construct/register before the timer except cases explicitly measuring lifecycle/startup.
                prepared = prepare(case, n, enabled, args.wrap)
                with external_tracer(legacy, args.wrap):
                    start = time.perf_counter_ns()
                    prepared.run()
                    elapsed = time.perf_counter_ns() - start
                pair['profiled_ns' if enabled else 'control_ns'] = max(1, elapsed)
                if enabled:
                    checks = check_hits(prepared)
                    if any(c['observed'] != c['expected'] for c in checks):
                        result['status'] = 'invalid'
                del prepared
            if i >= args.warmups:
                result['pairs'].append(pair)
            if checks:
                result['checks'].append({'sample': i - args.warmups, 'targets': checks})
        result['warnings'] = list(dict.fromkeys(str(w.message) for w in caught))[:20]
    if result['status'] == 'invalid':
        result['reason'] = 'observed line hit counts do not match the workload oracle'
    elif any('inaccurate' in w.lower() and 'tsc' in w.lower() for w in result['warnings']):
        result['status'] = 'invalid'
        result['reason'] = 'profiler reported unreliable TSC timings'
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--case', choices=CASES, required=True)
    p.add_argument('--samples', type=int, required=True)
    p.add_argument('--warmups', type=int, required=True)
    p.add_argument('--scale', type=float, required=True)
    p.add_argument('--wrap', action='store_true')
    args = p.parse_args()
    print(json.dumps(execute(args), allow_nan=False))


if __name__ == '__main__':
    main()
