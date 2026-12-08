"""Named opt-in cohorts; the original worker and its fingerprint stay frozen."""
from dataclasses import dataclass
import hashlib
from pathlib import Path

from .workloads import CASES as ORIGINAL, Case


@dataclass(frozen=True)
class Spec:
    case: Case
    operation: str
    parameter: int = 0
    metric: str = 'timing'


EXTRA = {}


def add(name, family, units, description, operation=None, parameter=0, metric='timing'):
    EXTRA[name] = Spec(Case(name, family, units, description), operation or name, parameter, metric)


for operation in ('registered', 'active', 'dense', 'sparse'):
    for size in (10, 100, 1000, 10000):
        add(f'{operation}_{size}', 'scaling', 10000 if operation == 'registered' else max(1, 10000 // size),
            f'{operation}: {size} functions or executable statements; units are repetitions', operation, size)
for fraction in (0, 1, 10, 50, 100):
    add(f'selective_{fraction}', 'scaling', 10000, f'{fraction}% of calls registered; fixed 100-call schedule', 'selective', fraction)
for operation in ('exceptions', 'exception_unwind', 'code_churn', 'interleaved_profilers'):
    add(operation, 'stress', 1000 if operation != 'code_churn' else 200, operation.replace('_', ' '))
for operation in ('json_pipeline', 'graph_walk', 'object_dispatch', 'numeric_pipeline'):
    add(operation, 'applications', 100, operation.replace('_', ' '))
for operation in ('register_functions', 'extract_stats', 'dump_stats', 'load_stats', 'format_stats', 'merge_stats'):
    add(operation, 'api', 1000, operation.replace('_', ' ') + '; units are input functions', metric='api')
add('disabled_decorator', 'api', 100000, 'Calls through line_profiler.profile with profiling disabled')
for operation in ('memory_registered', 'memory_observed', 'memory_sessions'):
    for size in (1000, 10000):
        add(f'{operation}_{size}', 'memory', 1, f'{size} distinct functions; fresh process per arm', operation, size, 'memory')

CASES = {**ORIGINAL, **{k: v.case for k, v in EXTRA.items()}}
SUITES = {
    'smoke': ('tight_loop', 'many_calls', 'calls_unprofiled'),
    'reference': ('tight_loop', 'many_calls', 'calls_unprofiled'),
    'standard': tuple(ORIGINAL),
    **{f: tuple(k for k,v in EXTRA.items() if v.case.family == f)
       for f in ('scaling', 'memory', 'api', 'applications', 'stress')},
}
SUITES['full'] = tuple(CASES)


def select(names=None, families=None, suites=None):
    selected = set(names or ())
    selected.update(c.name for c in CASES.values() if c.family in (families or ()))
    for suite in suites or ():
        selected.update(SUITES[suite])
    if not selected:
        selected.update(SUITES['standard'])
    return [c for c in CASES.values() if c.name in selected]


def signatures(names):
    """Legacy cases use the unchanged native suite_id. Extensions have an
    additional protocol ID; selecting unrelated cases does not affect it."""
    root = Path(__file__).resolve().parent
    selected = sorted(set(names).intersection(EXTRA))
    if not selected:
        return {}
    digest = hashlib.sha256()
    for filename in ('catalog.py', 'advanced_worker.py'):
        digest.update(filename.encode())
        digest.update((root / filename).read_bytes())
    return {n: hashlib.sha256(digest.digest() + n.encode()).hexdigest() for n in selected}
