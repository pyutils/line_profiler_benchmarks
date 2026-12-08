"""Opt-in measurement worker. Never alter the historical reference worker.

Timing pairs share the same work and inputs. API durations use a no-op
control (not a slowdown). Memory arms run in independent fresh processes.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext, redirect_stdout
import gc
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import warnings

from .catalog import EXTRA
from .compat import capabilities, make_profiler
from .worker import external_tracer


class Unsupported(Exception):
    pass


def generated(count, statements=1, stride=1, suffix=""):
    # Distinct code objects with deterministic source locations. Use real
    # source in linecache so formatting API benchmarks can recover it.
    import linecache
    source = []
    for i in range(count):
        source.append(f'def f{i}(x):\n')
        for _ in range(statements):
            source.append('    x += 1\n' + '\n' * (stride-1))
        source.append('    return x\n')
    text = ''.join(source)
    filename = f'<lpbench-generated-{count}-{statements}-{stride}{suffix}>'
    linecache.cache[filename] = (len(text), None, text.splitlines(True), filename)
    ns = {}
    exec(compile(text, filename, 'exec'), ns)
    return [ns[f'f{i}'] for i in range(count)]


def expected(fn, hits, offset=1):
    return (fn, fn.__code__.co_firstlineno + offset, hits)


def validate(prof, checks):
    timings = prof.get_stats().timings
    index = {(filename, first, name, lineno): hits
             for (filename, first, name), rows in timings.items()
             for lineno, hits, _ in rows}
    errors = []
    for fn, line, count in checks:
        code = fn.__code__
        hits = index.get((code.co_filename, code.co_firstlineno, getattr(code, 'co_qualname', fn.__name__), line), 0)
        if hits != count:
            errors.append({'target': fn.__name__, 'line': line, 'expected': count, 'observed': hits})
    return errors


def leaf(x):
    return x + 1


def raise_leaf(x):
    raise ValueError(x)


def unwind(x):
    return raise_leaf(x)


def catch_leaf(x):
    try:
        raise ValueError(x)
    except ValueError:
        return x + 1


def json_pipeline(x):
    row = json.loads('{"value": 3, "names": ["a", "b", "c"]}')
    row['value'] += x
    return json.dumps(row, sort_keys=True)


def graph_walk(x):
    seen = set()
    todo = [0]
    while todo:
        node = todo.pop()
        if node in seen:
            continue
        seen.add(node)
        if node < 24:
            todo.extend((node + 1, node + 2))
    return len(seen) + x


class Counter:
    def __init__(self, x):
        self.x = x

    def add(self, n):
        self.x += n
        return self.x


def object_dispatch(x):
    obj = Counter(x)
    for i in range(20):
        obj.add(i)
    return obj.x


def numeric_pipeline(x):
    acc = x
    for i in range(100):
        if i % 2:
            acc += i * i
        else:
            acc -= i
    return acc


def prepare(spec, n, enabled, wrap, tmp):
    op, size = spec.operation, spec.parameter
    prof = make_profiler(wrap)
    checks = []
    finish = lambda: []
    def invoke(work):
        def run():
            with prof if enabled else nullcontext():
                work()
        return run
    def reg(functions):
        for fn in functions:
            prof.add_function(fn)
    def repeat(fn):
        def work():
            for i in range(n):
                fn(i)
        return work
    if op in ('registered', 'active', 'dense', 'sparse'):
        fns = generated(size) if op in ('registered', 'active') else generated(1, size, 10 if op == 'sparse' else 1)
        reg(fns)
        if op == 'active':
            def work():
                for i in range(n):
                    for fn in fns:
                        fn(i)
            checks = [expected(fn, n) for fn in fns]
        else:
            work = repeat(fns[0])
            checks = [expected(fns[0], n)]
            if op in ('dense', 'sparse'):
                checks += [expected(fns[0], n, 1+(size-1)*(10 if op == 'sparse' else 1))]
        run = invoke(work)
    elif op == 'selective':
        prof.add_function(leaf)
        # Both arms execute precisely the same deterministic schedule.
        def other(x):
            return x + 1
        schedule = [leaf if i % 100 < size else other for i in range(n)]
        def work():
            for i, fn in enumerate(schedule):
                fn(i)
        run = invoke(work)
        checks = [expected(leaf, sum(fn is leaf for fn in schedule))]
    elif op in ('exceptions', 'exception_unwind'):
        if op == 'exceptions':
            reg([catch_leaf])
            run = invoke(repeat(catch_leaf))
            checks = [expected(catch_leaf, n, 2)]
        else:
            reg([unwind, raise_leaf])
            def work():
                for i in range(n):
                    try:
                        unwind(i)
                    except ValueError:
                        pass
            run = invoke(work)
            checks = [expected(unwind, n), expected(raise_leaf, n)]
    elif op == 'interleaved_profilers':
        second = make_profiler(wrap)
        reg([leaf]); second.add_function(unwind)
        def run():
            # The inner session must not destroy the outer one. Separate
            # target functions and exact hit oracles reveal lost ownership.
            with prof if enabled else nullcontext():
                for i in range(n):
                    leaf(i)
                    with second if enabled else nullcontext():
                        try:
                            unwind(i)
                        except ValueError:
                            pass
                    leaf(i)
        checks = [expected(leaf, 2*n)]
        finish = lambda: validate(second, [expected(unwind, n)])
    elif op == 'code_churn':
        # New code objects with distinct source locations in a long-lived
        # profiler. Validate outside the timed interval.
        created = []
        def run():
            for i in range(n):
                fn = generated(1, suffix=f'-{i}')[0]
                created.append(fn)
                if enabled:
                    prof.add_function(fn)
                with prof if enabled else nullcontext():
                    fn(i)
        finish = lambda: validate(prof, [expected(fn, 1) for fn in created])
    elif spec.case.family == 'applications':
        fn = globals()[op]
        reg([fn])
        run = invoke(repeat(fn))
        checks = [expected(fn, n)]
    elif op == 'disabled_decorator':
        import line_profiler
        decorator = getattr(line_profiler, 'profile', None)
        if decorator is None:
            raise Unsupported('global profile decorator unavailable')
        if not hasattr(decorator, 'disable'):
            raise Unsupported('explicit global disable API unavailable')
        decorator.disable()
        fn = decorator(leaf) if enabled else leaf
        run = repeat(fn)
        finish = lambda: [] if fn(3) == 4 else [{'reason': 'incorrect decorated return'}]
    elif spec.metric == 'api':
        import line_profiler
        fns = generated(n)
        # Input preparation is identical in both arms. The no-op control
        # makes the absolute timed operation the useful metric.
        if op != 'register_functions':
            reg(fns)
            with prof:
                for fn in fns:
                    fn(1)
        path = tmp / 'stats.lprof'
        if op == 'load_stats':
            prof.dump_stats(str(path))
        if op == 'merge_stats':
            stats = prof.get_stats()
            if not hasattr(stats, '__add__'):
                raise Unsupported('LineStats merge unavailable')
        output = []
        def operation():
            if op == 'register_functions':
                reg(fns)
            elif op == 'extract_stats':
                output.append(prof.get_stats())
            elif op == 'dump_stats':
                prof.dump_stats(str(path))
            elif op == 'load_stats':
                loader = getattr(line_profiler, 'load_stats', None)
                if loader is None:
                    from line_profiler.line_profiler import load_stats as loader
                output.append(loader(str(path)))
            elif op == 'format_stats':
                stream = io.StringIO()
                prof.print_stats(stream=stream)
                output.append(stream.getvalue())
            elif op == 'merge_stats':
                output.append(stats + stats)
        run = operation if enabled else lambda: None
        def finish():
            if op == 'register_functions':
                with prof:
                    for fn in fns:
                        fn(0)
                return validate(prof, [expected(fn, 1) for fn in fns])
            if op == 'dump_stats':
                if not path.is_file() or not path.stat().st_size:
                    return [{'reason': 'missing dump'}]
                return []
            if not output:
                return [{'reason': 'missing API output'}]
            if op == 'format_stats':
                return [] if 'Total time' in output[0] else [{'reason': 'missing report'}]
            value = output[0]
            hits = sum(h for rows in value.timings.values() for _, h, _ in rows)
            return [] if hits == n * 2 * (2 if op == 'merge_stats' else 1) else [{'reason': 'wrong output hit count', 'observed': hits}]
    else:
        raise ValueError(op)
    return run, lambda: validate(prof, checks) + finish() if enabled else []


def rss():
    # Linux current RSS; ru_maxrss is process lifetime high-water RSS.
    # Fresh subprocess per arm avoids contamination by preceding samples.
    import resource
    return (int(Path('/proc/self/statm').read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE'),
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)


def memory_arm(spec, enabled, wrap):
    if not sys.platform.startswith('linux'):
        raise Unsupported('memory suite currently requires Linux /proc RSS')
    size = spec.parameter
    fns = generated(size)
    gc.collect()
    start_rss, start_peak = rss()
    start = time.perf_counter_ns()
    prof = make_profiler(wrap) if enabled else None
    rounds = 5 if spec.operation == 'memory_sessions' else 1
    failures = []
    if enabled:
        for fn in fns:
            prof.add_function(fn)
    for _ in range(rounds):
        if spec.operation != 'memory_registered':
            with prof if enabled else nullcontext():
                for fn in fns:
                    fn(0)
    elapsed = max(1, time.perf_counter_ns()-start)
    retained, peak = rss()
    if enabled and spec.operation != 'memory_registered':
        failures = validate(prof, [expected(fn, rounds) for fn in fns])
    if enabled and spec.operation == 'memory_registered':
        with prof:
            for fn in fns:
                fn(0)
        failures = validate(prof, [expected(fn, 1) for fn in fns])
    del prof
    gc.collect()
    released, _ = rss()
    return {'ns': elapsed, 'start_rss': start_rss, 'start_peak': start_peak,
            'retained_rss': retained, 'peak_rss': peak, 'released_rss': released, 'errors': failures[:20]}


def execute(args):
    spec = EXTRA[args.case]
    n = spec.parameter if spec.metric == 'memory' else max(1, round(spec.case.units * args.scale))
    from line_profiler import _line_profiler as ext
    legacy = capabilities()['backend'] == 'legacy'
    result = dict(name=args.case, family=spec.case.family, units=n, status='ok',
                  measurement_kind=spec.metric, parameter=spec.parameter, operation=spec.operation,
                  timer=getattr(ext, '_tsc_status', lambda: 'not implemented')(),
                  backend='legacy' if legacy else 'monitoring', pairs=[], checks=[], warnings=[])
    if spec.metric == 'memory' and (not sys.platform.startswith('linux') or args.wrap):
        return dict(result, status='skipped', reason='memory protocol requires native Linux without external wrapping')
    try:
        with warnings.catch_warnings(record=True) as caught, tempfile.TemporaryDirectory(prefix='lpbench-extra-') as tmp:
            warnings.simplefilter('always')
            for i in range(args.samples + args.warmups):
                pair = {}; errors = []
                for enabled in ((False, True) if i % 2 == 0 else (True, False)):
                    arm = 'profiled' if enabled else 'control'
                    gc.collect()
                    if spec.metric == 'memory':
                        cmd = [sys.executable, '-m', 'lpbench.advanced_worker', '--case', args.case,
                               '--memory-arm', arm]
                        proc = subprocess.run(cmd, check=True, text=True, capture_output=True)
                        data = json.loads(proc.stdout)
                        pair[arm+'_ns'] = data.pop('ns')
                        errors.extend(data.pop('errors'))
                        pair[arm+'_memory'] = data
                    else:
                        run, check = prepare(spec, n, enabled, args.wrap, Path(tmp))
                        with external_tracer(legacy, args.wrap):
                            start = time.perf_counter_ns()
                            run()
                            pair[arm+'_ns'] = max(1, time.perf_counter_ns()-start)
                        errors.extend(check())
                        del run, check
                if i >= args.warmups:
                    result['pairs'].append(pair)
                if errors:
                    result['status'] = 'invalid'
                    result['checks'].append({'sample': i-args.warmups, 'errors': errors[:20]})
            result['warnings'] = list(dict.fromkeys(str(w.message) for w in caught))[:20]
    except Unsupported as exc:
        return dict(result, status='skipped', reason=str(exc))
    if result['status'] == 'invalid':
        result['reason'] = 'correctness oracle failed'
    elif any('inaccurate' in w.lower() and 'tsc' in w.lower() for w in result['warnings']):
        result.update(status='invalid', reason='profiler reported unreliable TSC timings')
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--case', choices=EXTRA, required=True)
    p.add_argument('--samples', type=int, default=7)
    p.add_argument('--warmups', type=int, default=2)
    p.add_argument('--scale', type=float, default=1)
    p.add_argument('--wrap', action='store_true')
    p.add_argument('--memory-arm', choices=['profiled', 'control'])
    args = p.parse_args()
    data = memory_arm(EXTRA[args.case], args.memory_arm == 'profiled', args.wrap) if args.memory_arm else execute(args)
    print(json.dumps(data, allow_nan=False))


if __name__ == '__main__':
    main()
