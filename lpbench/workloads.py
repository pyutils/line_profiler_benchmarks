"""Fixed-work workloads. The marked line is a correctness oracle, not a timer.

These are newly specified workloads inspired by PR #450's scenario names;
not a copy of the unpublished original benchmark implementations.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
import inspect
from pathlib import Path
import subprocess
import sys
import threading
from typing import Callable


@dataclass(frozen=True)
class Case:
    name: str
    family: str
    units: int
    description: str
    optional: bool = False


CASES = {c.name: c for c in [
    Case('tight_loop', 'sync', 100_000, 'One profiled loop; two executable lines per iteration.'),
    Case('many_calls', 'sync', 20_000, 'Repeated calls to a one-line profiled function.'),
    Case('calls_unprofiled', 'sync', 1_000, 'Profiled caller enters an unprofiled 100-iteration loop.'),
    Case('recursive', 'sync', 250, 'Repeated 40-deep recursive calls.'),
    Case('shallow_after_deep', 'sync', 10_000, 'A 200-deep call followed by many shallow calls.'),
    Case('generators', 'sync', 1_000, 'Exhaust generators yielding ten times each.'),
    Case('hot_decorated', 'sync', 5_000, 'Enable/disable through a decorated function on every call.'),
    Case('wrap_both', 'sync', 3_000, 'Nested decorated caller and callee; both profiled.'),
    Case('async_calls', 'async', 5_000, 'Sequential awaits of a profiled coroutine.'),
    Case('async_tasks', 'async', 500, 'Interleaved tasks yielding to the event loop.'),
    Case('threads_8', 'threads', 2_000, 'Eight simultaneously active workers; shared target.'),
    Case('threads_64', 'threads', 250, 'Sixty-four simultaneously active workers; shared target.'),
    Case('thread_churn', 'threads', 12, 'Repeated fresh batches of four threads, 200 calls each.'),
    Case('threads_distinct', 'threads', 1_000, 'Eight simultaneous workers, two distinct targets.'),
    Case('cy_tight_loop', 'cython', 100_000, 'Compiled line-traced loop.', True),
    Case('cy_many_calls', 'cython', 20_000, 'Repeated Python-to-Cython calls.', True),
    Case('cy_recursive', 'cython', 250, 'Repeated directly recursive Cython calls.', True),
    Case('enable_disable', 'lifecycle', 5_000, 'Empty profiling sessions versus null contexts.'),
    Case('import_time', 'startup', 1, 'Fresh interpreter importing line_profiler versus pass.'),
    Case('first_profiler', 'startup', 1, 'Fresh import plus first profiler versus import alone.'),
]}


def tight(n):
    total = 0
    for i in range(n):
        total += i  # bench-hit
    return total


def leaf(n):
    return n + 1  # bench-hit


def unprofiled(n):
    total = 0
    for i in range(n):
        total += i
    return total


def outer(n):
    return unprofiled(n)  # bench-hit


def recursive(n):
    if n:  # bench-hit
        return recursive(n - 1) + 1
    return 0


def generator(n):
    for i in range(n):
        yield i  # bench-hit


def nested(n, inner):
    return inner(n)  # bench-hit


async def async_leaf(n):
    return n + 1  # bench-hit


async def async_yield(n):
    await asyncio.sleep(0)
    return n + 1  # bench-hit


async def async_sequential(n):
    for i in range(n):
        await async_leaf(i)


async def async_concurrent(n):
    await asyncio.gather(*(async_yield(i) for i in range(n)))


def thread_a(n):
    return n + 1  # bench-hit


def thread_b(n):
    return n + 2  # bench-hit


def repeat(fn, n, arg=None):
    for i in range(n):
        fn(i if arg is None else arg)


def threaded(prof, enabled, workers, calls, distinct=False):
    # Start all workers before they do measured calls; this deliberately
    # tests overlapping sessions, not just a pool of sequential sessions.
    barrier = threading.Barrier(workers, timeout=30)

    def worker(i):
        with prof if enabled else nullcontext():
            barrier.wait()
            repeat(thread_b if distinct and i % 2 else thread_a, calls)
            barrier.wait()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(worker, i) for i in range(workers)]
        for future in futures:
            future.result()


@dataclass
class Prepared:
    run: Callable[[], None]
    expected: list[tuple[Callable, int]]
    profiler: object | None


def hit_lineno(fn):
    """Locate a marker in Python or in the installed Cython fixture."""
    if fn.__module__.startswith('lpbench_cython'):
        import lpbench_cython.kernels as kernels
        source = Path(kernels.__file__).with_name('kernels.pyx')
        lines = source.read_text(encoding='utf8').splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith(f'def {fn.__name__}('))
        return next(i + 1 for i in range(start, len(lines)) if '# bench-hit' in lines[i])
    lines, start = inspect.getsourcelines(fn)
    return start + next(i for i, line in enumerate(lines) if '# bench-hit' in line)


def prepare(case, n, enabled, wrap):
    from line_profiler import LineProfiler

    name = case.name
    if name in ('import_time', 'first_profiler'):
        code = ('import line_profiler' if enabled else 'pass') if name == 'import_time' else (
            'import line_profiler; line_profiler.LineProfiler()' if enabled else 'import line_profiler')
        return Prepared(lambda: subprocess.run([sys.executable, '-c', code], check=True,
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE), [], None)

    prof = LineProfiler(wrap_trace=wrap)
    expected = []
    if name == 'tight_loop':
        expected, run = [(tight, n)], lambda: tight(n)
    elif name == 'many_calls':
        expected, run = [(leaf, n)], lambda: repeat(leaf, n)
    elif name == 'calls_unprofiled':
        expected, run = [(outer, n)], lambda: repeat(outer, n, 100)
    elif name == 'recursive':
        expected, run = [(recursive, n * 41)], lambda: repeat(recursive, n, 40)
    elif name == 'shallow_after_deep':
        def run():
            recursive(200)
            repeat(recursive, n, 1)
        expected = [(recursive, 201 + 2 * n)]
    elif name == 'generators':
        expected, run = [(generator, 10 * n)], lambda: repeat(lambda _: list(generator(10)), n)
    elif name == 'hot_decorated':
        wrapped = prof(leaf) if enabled else leaf
        return Prepared(lambda: repeat(wrapped, n), [(leaf, n)], prof)
    elif name == 'wrap_both':
        inner = prof(leaf) if enabled else leaf
        wrapped = prof(nested) if enabled else nested
        return Prepared(lambda: repeat(lambda i: wrapped(i, inner), n), [(leaf, n), (nested, n)], prof)
    elif name == 'async_calls':
        expected, run = [(async_leaf, n)], lambda: asyncio.run(async_sequential(n))
    elif name == 'async_tasks':
        expected, run = [(async_yield, n)], lambda: asyncio.run(async_concurrent(n))
    elif name.startswith('threads_') or name == 'thread_churn':
        workers = {'threads_8': 8, 'threads_64': 64, 'threads_distinct': 8, 'thread_churn': 4}[name]
        distinct = name == 'threads_distinct'
        if name == 'thread_churn':
            expected = [(thread_a, n * workers * 200)]
            def run():
                for _ in range(n):
                    threaded(prof, enabled, workers, 200)
        else:
            expected = [(thread_a, n * (workers // 2 if distinct else workers))]
            if distinct:
                expected.append((thread_b, n * workers // 2))
            run = lambda: threaded(prof, enabled, workers, n, distinct)
        for fn, _ in expected:
            prof.add_function(fn)
        return Prepared(run, expected, prof)
    elif name.startswith('cy_'):
        from lpbench_cython import kernels
        if name == 'cy_tight_loop':
            expected, run = [(kernels.cy_tight, n)], lambda: kernels.cy_tight(n)
        elif name == 'cy_many_calls':
            expected, run = [(kernels.cy_leaf, n)], lambda: repeat(kernels.cy_leaf, n)
        else:
            expected, run = [(kernels.cy_recursive, n * 41)], lambda: repeat(kernels.cy_recursive, n, 40)
    elif name == 'enable_disable':
        prof.add_function(leaf)
        def run():
            for _ in range(n):
                with prof if enabled else nullcontext():
                    pass
        return Prepared(run, [], prof)
    else:
        raise ValueError(name)

    for fn, _ in expected:
        prof.add_function(fn)

    def invoke():
        with prof if enabled else nullcontext():
            run()

    return Prepared(invoke, expected, prof)


def check_hits(prepared):
    if not prepared.expected:
        return []
    stats = prepared.profiler.get_stats().timings
    checks = []
    for fn, expected in prepared.expected:
        lineno = hit_lineno(fn)
        first = fn.__code__.co_firstlineno
        name = getattr(fn.__code__, 'co_qualname', fn.__name__)
        observed = sum(hits for (_, start, qualname), rows in stats.items()
                       if start == first and qualname == name
                       for line, hits, _ in rows if line == lineno)
        checks.append({'target': name, 'line': lineno, 'expected': expected, 'observed': observed})
    return checks
