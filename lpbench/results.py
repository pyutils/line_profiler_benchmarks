"""Raw run format, comparisons and append-only history."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
from statistics import median
import os
import tempfile

SCHEMA = 1


def read_run(path):
    path = Path(path)
    data = json.loads(path.read_text(encoding='utf8'))
    validate(data)
    return data


def validate(run):
    if run.get('schema_version') != SCHEMA or run.get('kind') != 'measurement':
        raise ValueError('not a supported raw measurement record')
    for key in ('run_id', 'timestamp_utc', 'suite_id', 'machine', 'environment', 'config', 'target', 'cases'):
        if key not in run:
            raise ValueError(f'missing field {key}')
    names = set()
    for case in run['cases']:
        if case['name'] in names:
            raise ValueError(f'duplicate case: {case["name"]}')
        names.add(case['name'])
        if case['status'] not in ('ok', 'invalid', 'error', 'skipped'):
            raise ValueError('unknown status')
        pairs = case.get('pairs', [])
        if case['status'] == 'ok' and len(pairs) != run['config']['samples']:
            raise ValueError(f'incomplete samples: {case["name"]}')
        for pair in pairs:
            if case.get('measurement_kind') == 'memory':
                for arm in ('profiled_memory', 'control_memory'):
                    fields = ('start_rss', 'start_peak', 'retained_rss', 'peak_rss', 'released_rss')
                    if not isinstance(pair.get(arm), dict) or any(type(pair[arm].get(k)) is not int or pair[arm][k] < 0 for k in fields):
                        raise ValueError('invalid memory measurement')
            if any(not isinstance(pair.get(k), int) or isinstance(pair[k], bool) or pair[k] <= 0
                   for k in ('control_ns', 'profiled_ns')):
                raise ValueError('nonpositive or invalid elapsed time')
    if not names:
        raise ValueError('empty run')
    return run


def dump(run, path, exclusive=False):
    validate(run)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(run, indent=2, sort_keys=True, allow_nan=False) + '\n'
    # Write a complete file before exposing it. A hard link provides an
    # atomic, no-clobber publication for immutable measurements; mutable
    # reports use atomic replacement instead. The temp file is on the same FS.
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.lpbench-')
    try:
        with os.fdopen(fd, 'w', encoding='utf8') as stream:
            stream.write(payload)
        if exclusive:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def summarize(case):
    if case['status'] != 'ok' or not case.get('pairs'):
        return None
    pairs = case['pairs']
    controls = [p['control_ns'] for p in pairs]
    profiled = [p['profiled_ns'] for p in pairs]
    ratios = [p['profiled_ns'] / p['control_ns'] for p in pairs]
    ratio = median(ratios)
    prof = median(profiled)
    added = median([b - a for a, b in zip(controls, profiled)])
    summary = {'control_ns': median(controls), 'profiled_ns': prof,
            'overhead_ns': added,
            **({'added_ns_per_unit': added / case['units']} if case.get('units', 0) > 0 else {}),
            'ratio': ratio, 'ratio_mad_relative': median([abs(r - ratio) for r in ratios]) / ratio,
            'profiled_mad_relative': median([abs(x - prof) for x in profiled]) / prof}
    if case.get('measurement_kind') == 'memory':
        for label, end, start in [('retained', 'retained_rss', 'start_rss'),
                                  ('peak', 'peak_rss', 'start_peak'),
                                  ('released', 'released_rss', 'start_rss')]:
            summary[label + '_added_bytes'] = median(
                (p['profiled_memory'][end]-p['profiled_memory'][start]) -
                (p['control_memory'][end]-p['control_memory'][start]) for p in pairs)
    if case.get('measurement_kind') in ('api', 'memory'):
        for k in ('ratio', 'ratio_mad_relative', 'overhead_ns', 'added_ns_per_unit'):
            summary.pop(k, None)
    return summary


# Match the measurement protocol and execution environment, not the code under test.
# Actual clock may legitimately change across versions under the same requested policy.
def compatibility(a, b):
    keys = ('suite_id', 'machine', 'environment')
    problems = [k for k in keys if a[k] != b[k]]
    if a['target'].get('build_toolchain') != b['target'].get('build_toolchain'):
        problems.append('target.build_toolchain')
    for k in ('backend', 'wrap', 'tsc', 'scale', 'samples', 'warmups'):
        if a['config'].get(k) != b['config'].get(k):
            problems.append('config.' + k)
    return problems


def compare(a, b, threshold=0.10):
    if not math.isfinite(threshold) or threshold < 0:
        raise ValueError('threshold must be finite and nonnegative')
    before = {c['name']: c for c in a['cases']}
    after = {c['name']: c for c in b['cases']}
    rows = []
    for name in sorted(before.keys() | after.keys()):
        left, right = before.get(name), after.get(name)
        row = {'name': name, 'before_status': left['status'] if left else 'missing',
               'after_status': right['status'] if right else 'missing'}
        if not left or not right:
            row['verdict'] = 'incomplete'
        elif left['status'] == right['status'] == 'skipped' and left.get('reason') == right.get('reason'):
            row['verdict'] = 'skipped'
        elif left['status'] != 'ok' or right['status'] != 'ok':
            row['verdict'] = 'correctness-regression' if left['status'] == 'ok' and right['status'] in ('invalid', 'error') else 'incomplete'
        elif (left['units'], left.get('backend'), left.get('fixture_version'), left.get('fixture_source_sha256'), left.get('case_id'), left.get('measurement_kind')) != (right['units'], right.get('backend'), right.get('fixture_version'), right.get('fixture_source_sha256'), right.get('case_id'), right.get('measurement_kind')):
            row['verdict'] = 'incompatible-case'
        elif left.get('measurement_kind') in ('memory', 'api'):
            # Not comparable as a slowdown ratio. Use specialized descriptive reports.
            row.update(verdict='specialized-metric', before_metric=summarize(left), after_metric=summarize(right))
        else:
            x, y = summarize(left), summarize(right)
            change = y['ratio'] / x['ratio'] - 1
            raw_change = y['profiled_ns'] / x['profiled_ns'] - 1
            control_change = y['control_ns'] / x['control_ns'] - 1
            # Conservative descriptive noise floor, not a formal hypothesis test.
            floor = max(threshold, 3 * (x['ratio_mad_relative'] + y['ratio_mad_relative']))
            raw_floor = max(threshold, 3 * (x['profiled_mad_relative'] + y['profiled_mad_relative']))
            verdict = 'regression' if change > floor and raw_change > raw_floor else (
                'improvement' if change < -floor and raw_change < -raw_floor else (
                    'investigate' if abs(change) > floor or abs(raw_change) > raw_floor else 'within-noise'))
            row.update(before=x, after=y, ratio_change=change, raw_change=raw_change,
                       control_change=control_change, noise_floor=floor, verdict=verdict,
                       timer_before=left.get('timer'), timer_after=right.get('timer'))
        rows.append(row)
    return rows


def _safe(value):
    return re.sub(r'[^a-zA-Z0-9._-]', '_', str(value)).strip('.')[:100] or 'unknown'


def record(run, root):
    machine = _safe(run['machine'])
    revision = _safe(run['target']['revision'])[:16]
    name = f'{_safe(run["timestamp_utc"])}-{revision}-{_safe(run["run_id"])}.json'
    return dump(run, Path(root) / machine / name, exclusive=True)


def historical(root):
    records = []
    for path in sorted(Path(root).glob('*/*.json')):
        records.append((path, read_run(path)))
    return sorted(records, key=lambda item: (item[1]['timestamp_utc'], item[1]['run_id']))


def latest_compatible(root, candidate, baseline=None):
    """Choose an explicit compatible baseline or latest *measurement* time.

    Backfilled historical releases are not necessarily measured in release
    order. An explicit run ID or full commit hash is preferred for gating.
    """
    matches = []
    for p, r in historical(root):
        if r['run_id'] == candidate['run_id'] or compatibility(r, candidate):
            continue
        if {c['name'] for c in r['cases']} != {c['name'] for c in candidate['cases']}:
            continue
        if baseline is None:
            if (r['timestamp_utc'] >= candidate['timestamp_utc'] or
                    r['target']['revision'] == candidate['target']['revision']):
                continue
        elif baseline not in (r['run_id'], r['target']['revision'], r['target'].get('ref')):
            continue
        matches.append((p, r))
    if not matches:
        raise ValueError('no compatible run for requested baseline; use compare with an explicit measurement')
    return matches[-1]
