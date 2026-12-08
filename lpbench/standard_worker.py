"""Standalone Python 3.6-compatible worker; copied into historical images.

Do not import lpbench here. The controller stages the canonical kernels and
case sizes from workloads.py. All interpreter versions use this same worker.
"""
import argparse
import gc
import importlib.util
import inspect
import json
import sys
import time
import warnings
from contextlib import contextmanager


@contextmanager
def nullcontext():
    yield


def capabilities():
    import line_profiler as lp
    if importlib.util.find_spec('line_profiler._diagnostics') is None:
        backend = 'legacy'
    else:
        from line_profiler import _diagnostics as diag, _line_profiler as ext
        backend = 'legacy' if getattr(ext, 'USE_LEGACY_TRACE', diag.USE_LEGACY_TRACE) else 'monitoring'
    version = getattr(lp, '__version__', None)
    if version is None:
        # Old releases use setuptools metadata; modern releases need not
        # provide pkg_resources (removed in recent setuptools).
        try:
            from importlib.metadata import version as distribution_version
        except ImportError:
            from pkg_resources import get_distribution
            version = get_distribution('line_profiler').version
        else:
            version = distribution_version('line_profiler')
    return {'version': str(version), 'backend': backend}


def check_hits(prof, fn, expected):
    lines, first = inspect.getsourcelines(fn)
    lineno = first + next(i for i, line in enumerate(lines) if '# bench-hit' in line)
    name = getattr(fn.__code__, 'co_qualname', fn.__name__)
    observed = sum(hits for (_, start, qualname), rows in prof.get_stats().timings.items()
                   if start == fn.__code__.co_firstlineno and qualname == name
                   for line, hits, _ in rows if line == lineno)
    return {'target': name, 'line': lineno, 'expected': expected, 'observed': observed}


def execute(args):
    from line_profiler import LineProfiler, _line_profiler as ext
    import kernels
    n = max(1, round(kernels.UNITS[args.case] * args.scale))
    if args.case == 'tight_loop':
        fn, run = kernels.tight, lambda: kernels.tight(n)
    elif args.case == 'many_calls':
        fn, run = kernels.leaf, lambda: kernels.repeat(kernels.leaf, n)
    elif args.case == 'calls_unprofiled':
        fn, run = kernels.outer, lambda: kernels.repeat(kernels.outer, n, 100)
    else:
        raise ValueError(args.case)
    result = {'name': args.case, 'family': 'sync', 'units': n, 'status': 'ok',
              'timer': getattr(ext, '_tsc_status', lambda: 'not implemented')(),
              'backend': capabilities()['backend'], 'pairs': [], 'checks': [], 'warnings': []}
    # perf_counter_ns does not exist on 3.6. Use the same floating-point
    # perf_counter and conversion on all interpreters in this protocol.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        for i in range(args.warmups + args.samples):
            pair = {}
            for enabled in ((False, True) if i % 2 == 0 else (True, False)):
                gc.collect()
                prof = LineProfiler(wrap_trace=False) if hasattr(LineProfiler, 'wrap_trace') else LineProfiler()
                prof.add_function(fn)
                start = time.perf_counter()
                with prof if enabled else nullcontext():
                    run()
                elapsed = max(1, round((time.perf_counter() - start) * 1000000000))
                pair['profiled_ns' if enabled else 'control_ns'] = elapsed
                if enabled:
                    check = check_hits(prof, fn, n)
                    result['checks'].append({'sample': i - args.warmups, 'targets': [check]})
                    if check['observed'] != check['expected']:
                        result.update(status='invalid', reason='observed line hit counts do not match the workload oracle')
                del prof
            if i >= args.warmups:
                result['pairs'].append(pair)
        result['warnings'] = list(dict.fromkeys(str(w.message) for w in caught))[:20]
    if any('inaccurate' in w.lower() and 'tsc' in w.lower() for w in result['warnings']):
        result.update(status='invalid', reason='profiler reported unreliable TSC timings')
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--probe', action='store_true')
    p.add_argument('--case', choices=['tight_loop', 'many_calls', 'calls_unprofiled'])
    p.add_argument('--samples', type=int)
    p.add_argument('--warmups', type=int)
    p.add_argument('--scale', type=float)
    args = p.parse_args()
    if args.probe:
        data = capabilities()
        with open('/installed-packages.txt') as f:
            data['installed_packages'] = f.read().splitlines()
    else:
        data = execute(args)
    print(json.dumps(data, allow_nan=False))


if __name__ == '__main__':
    main()
