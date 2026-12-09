"""Reproducible, descriptive reports from one frozen historical campaign.

Never pool machines, interpreter builds, instrumentation policies, or suites.
A missing/failed case suppresses its whole fixed-cohort aggregate.
"""
from __future__ import annotations

from collections import Counter
import csv
import hashlib
import html
import json
import math
from pathlib import Path
import re
from statistics import mean


from . import historical, results

REPORT_SCHEMA = 1
CORE = ('tight_loop', 'many_calls', 'calls_unprofiled', 'recursive',
        'shallow_after_deep', 'generators', 'hot_decorated', 'wrap_both',
        'async_calls', 'async_tasks')
COLORS = ('#1463a3', '#c14819', '#21805e', '#8457a5', '#a37c0b',
          '#147d90', '#b54173', '#454545', '#6b7c25', '#8b5b43')


def geomean(values):
    values = list(values)
    return math.exp(mean(math.log(v) for v in values)) if values else None


def policy(cell):
    return tuple(cell[k] for k in ('backend', 'wrap', 'tsc'))


def label(target):
    ref = target['ref']
    return ref[:12] if re.fullmatch(r'[0-9a-f]{40,64}', ref) else ref


def resolve_manifest(args):
    from .cli import checked_history
    history = checked_history(args.history, writing=args.publish)
    if args.plan is not None:
        if args.publish:
            raise ValueError('--publish requires an archived campaign, not a local plan')
        path = args.plan.resolve()
        plan = historical.load_plan(path)
        history = Path(plan.get('history') or history).resolve()
    elif args.campaign:
        if not re.fullmatch(r'[0-9a-f]{32}', args.campaign):
            raise ValueError('campaign ID must be the full ID printed by campaigns')
        path = history.parent / 'campaigns' / args.campaign / 'manifest.json'
        plan = historical.load_plan(path)
    else:
        manifests = [(p, historical.load_plan(p)) for p in
                     (history.parent / 'campaigns').glob('*/manifest.json')]
        if not manifests:
            raise ValueError('no archived campaigns; use --plan or run historical first')
        path, plan = max(manifests, key=lambda item: (item[1]['created_utc'], item[1]['id']))
    return path, plan, history


def validate_cell(plan, cell, run):
    target, py = plan['targets'][cell['target']], plan['pythons'][cell['python']]
    cfg, rcfg = plan['config'], run['config']
    if (run['run_id'] != cell['run_id'] or run['suite_id'] != plan['suite_id']
            or run['machine'] != plan['machine'] or run['environment'] != py['environment']
            or run['target']['revision'] != target['revision']
            or run['target'].get('ref') != target['ref']
            or run['target'].get('campaign_id') != plan['id']
            or run['target'].get('provenance') != 'built-from-git'
            or any(rcfg.get(k) != cfg[k] for k in ('samples', 'warmups', 'scale'))
            or any(rcfg.get(k) != cell[k] for k in ('wrap', 'tsc'))
            or (cell['backend'] != 'auto' and rcfg['backend'] != cell['backend'])
            or {c['name'] for c in run['cases']} != set(cfg['cases'])
            or {c['name']: c['case_id'] for c in run['cases'] if 'case_id' in c} != cfg.get('case_ids', {})):
        raise ValueError(f'archived run does not match cell {cell["id"]}')
    counts = Counter(c['status'] for c in run['cases'])
    if 'counts' in cell and any(counts[s] != cell['counts'].get(s, 0)
                                for s in ('ok', 'invalid', 'error', 'skipped')):
        raise ValueError(f'case counts disagree with manifest for {cell["id"]}')


def collect(plan, path, history, requested=None, baseline=None):
    """Return complete case rows, fixed-cohort aggregates and provenance."""
    planned = plan['config']['cases']
    if not planned or len(planned) != len(set(planned)):
        raise ValueError('empty or duplicated planned case list')
    if requested and not set(requested).issubset(planned):
        raise ValueError('requested cases must occur in the campaign plan')
    if baseline is not None:
        matches = [i for i, t in enumerate(plan['targets'])
                   if baseline in (t['ref'], t['revision'])]
        if len(matches) != 1:
            raise ValueError('--baseline must be an exact ref or revision in the manifest')
        baseline_index = matches[0]
    else:
        baseline_index = None
    runs, families = {}, {}
    observations, cases = {}, []
    seen_cells, seen_runs = set(), set()
    for cell in plan['cells']:
        key = (cell['target'], cell['python'], *policy(cell))
        if key in seen_cells:
            raise ValueError('duplicate target/Python/policy cell')
        seen_cells.add(key)
        run = historical.cell_run(cell, path, history)
        if run is not None:
            validate_cell(plan, cell, run)
            if run['run_id'] in seen_runs:
                raise ValueError('duplicate run ID across cells')
            seen_runs.add(run['run_id'])
            runs[key] = run
            observations[key] = {c['name']: c for c in run['cases']}
            for c in run['cases']:
                if families.setdefault(c['name'], c['family']) != c['family']:
                    raise ValueError(f'inconsistent family for {c["name"]}')
    from .catalog import CASES, EXTRA
    for name in planned:
        families.setdefault(name, CASES[name].family if name in CASES else 'unknown')
    # Specialized metrics have their own plots, not slowdown aggregates.
    # Do not let a partial standard cohort redefine the historical headline.
    kinds = {c['name']: c.get('measurement_kind', 'timing') for obs in observations.values() for c in obs.values()}
    for name in planned:
        kinds.setdefault(name, EXTRA[name].metric if name in EXTRA else 'timing')
    timing = [name for name in planned if kinds[name] == 'timing']
    if requested and not set(requested).issubset(timing):
        raise ValueError('primary slowdown cohort requires timing cases')
    core = list(dict.fromkeys(requested)) if requested else [c for c in CORE if c in timing]
    if not core:
        core = list(timing)
    cohorts = {'selected' if requested else 'core': core}
    for family in sorted(set(families.values())):
        members = [c for c in timing if families[c] == family]
        if members:
            cohorts['family:' + family] = members
    # Keep case definitions (units and fixture fingerprint) fixed, even for
    # descriptive aggregates. A different signature is not a speedup.
    signatures = {}
    for obs in observations.values():
        for name, c in obs.items():
            if c['status'] == 'ok':
                signature = (c.get('units'), c.get('fixture_version'), c.get('fixture_source_sha256'), c.get('case_id'), c.get('measurement_kind'))
                signatures.setdefault(name, set()).add(signature)
    inconsistent = {name for name, sigs in signatures.items() if len(sigs) > 1}
    rows, summary_by_key = [], {}
    for cell in plan['cells']:
        key = (cell['target'], cell['python'], *policy(cell))
        run, obs = runs.get(key), observations.get(key, {})
        target, py = plan['targets'][cell['target']], plan['pythons'][cell['python']]['environment']
        common = {'target_index': cell['target'], 'python_index': cell['python'],
                  'ref': target['ref'], 'revision': target['revision'],
                  'commit_date': target['commit_date'], 'python': py['python'],
                  'requested_backend': cell['backend'], 'wrap': cell['wrap'], 'tsc': cell['tsc'],
                  'actual_backend': run['config']['backend'] if run else '',
                  'run_id': cell.get('run_id', ''), 'history_path': cell.get('history_path', ''),
                  'cell_status': cell['status'],
                  'toolchain': run['target'].get('build_toolchain') if run else None,
                  'fixture_build': cell.get('fixture_build', '')}
        for name in planned:
            c = obs.get(name)
            s = results.summarize(c) if c else None
            cases.append(dict(common, case=name, family=families[name],
                              status=c['status'] if c else cell['status'],
                              reason=c.get('reason', '') if c else cell.get('reason', ''),
                              units=c.get('units') if c else None,
                              measurement_kind=kinds[name], case_id=c.get('case_id') if c else None,
                              parameter=c.get('parameter') if c else None, operation=c.get('operation') if c else None,
                              timer=c.get('timer', '') if c else '',
                              fixture_version=c.get('fixture_version') if c else None,
                              fixture_source_sha256=c.get('fixture_source_sha256') if c else None, **(s or {})))
        for cohort, names in cohorts.items():
            counts = Counter(obs[n]['status'] if n in obs else cell['status'] for n in names)
            valid = [n for n in names if n in obs and results.summarize(obs[n]) is not None]
            row = dict(common, cohort=cohort, expected=len(names), valid=len(valid),
                       invalid=counts['invalid'], error=counts['error'], skipped=counts['skipped'],
                       status=cell['status'] if run is None else 'incomplete',
                       timers=sorted({obs[n].get('timer', 'unknown') for n in valid}),
                       missing_cases=[n for n in names if n not in valid])
            if run and names and len(valid) == len(names):
                if inconsistent.intersection(names):
                    row.update(status='incompatible-case', missing_cases=sorted(inconsistent.intersection(names)))
                else:
                    summaries = {n: results.summarize(obs[n]) for n in names}
                    summary_by_key[key, cohort] = summaries
                    row.update(status='ok', geomean_ratio=geomean(s['ratio'] for s in summaries.values()))
            rows.append(row)
    for row in rows:
        if row['status'] != 'ok':
            continue
        key = (row['target_index'], row['python_index'], row['requested_backend'], row['wrap'], row['tsc'])
        cohort = row['cohort']
        candidates = [i for i in range(len(plan['targets']))
                      if ((i, *key[1:]), cohort) in summary_by_key]
        i = baseline_index if baseline_index is not None else min(candidates)
        base = summary_by_key.get(((i, *key[1:]), cohort))
        current = summary_by_key[key, cohort]
        if base is None:
            continue
        a, b = runs[(i, *key[1:])], runs[key]
        if a['target'].get('build_toolchain') != b['target'].get('build_toolchain'):
            row['comparison_status'] = 'incompatible-toolchain'
            continue
        row.update(baseline_ref=plan['targets'][i]['ref'], baseline_revision=plan['targets'][i]['revision'],
                   baseline_backend=a['config']['backend'], baseline_run_id=a['run_id'],
                   profiled_speedup=geomean(base[n]['profiled_ns'] / current[n]['profiled_ns'] for n in current),
                   control_speedup=geomean(base[n]['control_ns'] / current[n]['control_ns'] for n in current),
                   normalized_speedup=geomean(base[n]['ratio'] / current[n]['ratio'] for n in current),
                   comparison_status='descriptive-backend-change' if a['config']['backend'] != b['config']['backend'] else 'descriptive')
        # Added time is useful only where the paired median is positive at both ends.
        if all(base[n]['overhead_ns'] > 0 and current[n]['overhead_ns'] > 0 for n in current):
            row['added_speedup'] = geomean(base[n]['overhead_ns'] / current[n]['overhead_ns'] for n in current)
    return {'schema_version': REPORT_SCHEMA, 'campaign_id': plan['id'],
            'manifest_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'suite_id': plan['suite_id'], 'machine': plan['machine'],
            'config': plan['config'], 'cohorts': cohorts, 'primary_cohort': next(iter(cohorts)),
            'inconsistent_cases': sorted(inconsistent),
            'baseline': baseline or 'first complete target in each Python/policy/cohort',
            'cell_counts': dict(Counter(c['status'] for c in plan['cells'])),
            'case_counts': dict(Counter(c['status'] for c in cases if c['cell_status'] == 'measured')),
            'targets': plan['targets'],
            'pythons': [p['environment'] for p in plan['pythons']],
            'rows': rows, 'cases': cases}


def write_csv(path, rows):
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open('w', newline='', encoding='utf8') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, sort_keys=True) if isinstance(v, (list, dict)) else v
                             for k, v in row.items()})


PLOT_FIELDS = {
    'geomean_ratio': ('Profiled / unprofiled runtime', '×', True),
    'profiled_speedup': ('Profiled runtime speedup vs baseline', '×', True),
    'ratio': ('Profiled / unprofiled runtime', '×', True),
    'added_ns_per_unit': ('Additional profiling time per workload unit', ' ns', False),
    'profiled_ns': ('API operation latency', ' ns', False),
    'retained_added_bytes': ('Additional retained RSS', ' B', False),
    'peak_added_bytes': ('Additional peak RSS growth', ' B', False),
    'released_added_bytes': ('Additional RSS after validation and destruction', ' B', False),
}


def plot_svg(report, pol, field, path, case=None):
    """Accessible SVG, with gaps for missing or incomparable measurements."""
    title, unit, logscale = PLOT_FIELDS[field]
    if case is None:
        rows = [r for r in report['rows'] if r['cohort'] == report['primary_cohort']]
    else:
        title = case + ': ' + title
        rows = [r for r in report['cases'] if r['case'] == case and r['status'] == 'ok'
                and case not in report.get('inconsistent_cases', [])]
    rows = [r for r in rows if (r['requested_backend'], r['wrap'], r['tsc']) == pol]
    by = {(r['target_index'], r['python_index']): r for r in rows}
    values = [r[field] for r in rows if r.get(field) is not None]
    if not values:
        path.unlink(missing_ok=True)
        return False
    if logscale:
        lower = min([1.0, *values]); upper = max([1.0, *values])
        if upper / lower < 1.3:
            lower /= 1.2; upper *= 1.2
        low, high = math.log(lower) - .06, math.log(upper) + .06
        ticks = sorted({v * 10.0**i for i in range(math.floor(low/math.log(10))-1, math.ceil(high/math.log(10))+1) for v in (1,2,5) if low <= math.log(v * 10.0**i) <= high})
        transform = math.log
    else:
        # Added time is signed: do not suppress negative, noisy observations.
        # Use linear axes with a zero reference and readable tick spacing.
        lower, upper = min(0.0, *values), max(0.0, *values)
        raw_step = max((upper-lower)/5, 1e-9)
        magnitude = 10**math.floor(math.log10(raw_step))
        step = next(x*magnitude for x in (1,2,5,10) if x*magnitude >= raw_step)
        lo_i, hi_i = math.floor(lower/step), math.ceil(upper/step)
        if hi_i == lo_i:
            hi_i += 1
        low, high = (lo_i-.12)*step, (hi_i+.12)*step
        ticks = [i*step for i in range(lo_i,hi_i+1)]
        transform = lambda v: v
    targets, pythons = report['targets'], report['pythons']
    width = max(1020, 130 * len(targets) + 180)
    height = 500 + 20 * math.ceil(len(pythons) / 5)
    left, right, top, bottom = 104, width - 72, 92, 382
    x = lambda i: left + (right-left) * (i / (len(targets)-1) if len(targets)>1 else .5)
    y = lambda v: bottom - (bottom-top)*(transform(v)-low)/(high-low)
    esc = lambda s: html.escape(str(s), quote=True)
    direction = 'higher is better' if field == 'profiled_speedup' else 'lower is better'
    cohort = 'one workload' if case else f'{len(report["cohorts"][report["primary_cohort"]])} fixed cases'
    method = ('Median paired difference in RSS growth' if field.endswith('_bytes') else
              'Median measured API latency' if field == 'profiled_ns' else
              'Baseline: ' + report['baseline'] if field == 'profiled_speedup' else
              'Median paired (profiled − control) / workload units' if field == 'added_ns_per_unit' else
              'Median paired ratio' if case else 'Geometric mean of median paired ratios')
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">',
             f'<title id="title">{esc(title)}</title><desc id="desc">{esc(method)}; missing values omitted. Open circles legacy, filled circles monitoring.</desc>',
             f'<rect width="{width}" height="{height}" fill="#fff"/>',
             '<g font-family="system-ui, sans-serif" fill="#1d2939">',
             f'<text x="{left}" y="30" font-size="23" font-weight="600">{esc(title)}</text>',
             f'<text x="{left}" y="53" font-size="13">{esc(report["machine"])} | {cohort} | {esc(" / ".join(pol))} | {direction}</text>',
             f'<text x="{left}" y="71" font-size="12" fill="#536273">{esc(method)} · {"log" if logscale else "linear"} scale</text>']
    for tick in ticks:
        pos = y(tick)
        parts.append(f'<path d="M{left} {pos:.2f}H{right}" stroke="#dbe1e8" stroke-width="1"/>')
        parts.append(f'<text x="{left-10}" y="{pos+4:.2f}" font-size="12" text-anchor="end">{tick:g}{unit}</text>')
    for i, t in enumerate(targets):
        parts.append(f'<text x="{x(i):.2f}" y="{bottom+23}" text-anchor="middle" font-size="12">{esc(label(t))}</text>')
        parts.append(f'<text x="{x(i):.2f}" y="{bottom+40}" text-anchor="middle" font-size="10" fill="#536273">{esc(t["commit_date"][:10])}</text>')
    for j, py in enumerate(pythons):
        color = COLORS[j % len(COLORS)]
        previous = None
        for i, t in enumerate(targets):
            row = by.get((i,j), {})
            value = row.get(field)
            if value is None:
                previous = None
                continue
            px, yy = x(i), y(value)
            if previous:
                parts.append(f'<path d="M{previous[0]:.2f} {previous[1]:.2f}L{px:.2f} {yy:.2f}" stroke="{color}" stroke-width="2.3" fill="none"/>')
            fill = '#fff' if row['actual_backend'] == 'legacy' else color
            parts.append(f'<circle cx="{px:.2f}" cy="{yy:.2f}" r="5" fill="{fill}" stroke="{color}" stroke-width="2"><title>{esc(label(t))} ({esc(t["revision"][:12])}) · Python {esc(py["python"])} · {esc(row["actual_backend"])} · {value:.3f}{unit}</title></circle>')
            previous = px, yy
        lx, ly = left + (j%5)*170, 454 + (j//5)*20
        parts.append(f'<path d="M{lx} {ly-4}h24" stroke="{color}" stroke-width="3"/><text x="{lx+30}" y="{ly}" font-size="12">Python {esc(py["python"])}</text>')
    parts.append(f'<text x="{left}" y="{height-12}" font-size="12" fill="#536273">○ legacy    ● monitoring    |    No line across missing measurements</text></g></svg>')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(parts)+'\n', encoding='utf8')
    return True


def report_policies(report):
    return list(dict.fromkeys((r['requested_backend'], r['wrap'], r['tsc']) for r in report['rows']))


def policy_suffix(policies, pol):
    return '' if len(policies) == 1 else '-' + str(policies.index(pol)+1)


def write_report(report, output):
    output.mkdir(parents=True, exist_ok=True)
    policies = report_policies(report)
    files = []
    primary = report['primary_cohort']
    md = ['# Historical line_profiler performance', '',
          f'Campaign `{report["campaign_id"]}` · machine `{report["machine"]}` · suite `{report["suite_id"]}`', '',
          f'Manifest SHA-256: `{report["manifest_sha256"]}`', '',
          '## Coverage', '',
          'Environments: ' + ', '.join(f'{k}: **{v}**' for k,v in sorted(report['cell_counts'].items())) + '.',
          '', 'Measured cases: ' + ', '.join(f'{k}: **{v}**' for k,v in sorted(report['case_counts'].items())) + '.', '',
          'Each aggregate uses a fixed named cohort, with equal weight per case. No numeric aggregate is produced unless every member is valid. Invalid/skipped/error cases remain in the case CSV. These are descriptive results, not regression gates. Changes in the actual tracing backend and timer are part of default user experience.', '',
          'Hardware: ' + str(report['pythons'][0].get('cpu', 'unknown')) + '; CPU governor: ' + str(report['pythons'][0].get('cpu_governor', 'unknown')) + '. See structured report for all interpreter/build metadata.', '',
          (f'Primary cohort ({len(report["cohorts"][primary])} cases): ' + ', '.join(f'`{n}`' for n in report['cohorts'][primary]) + '.' if report['cohorts'][primary] else 'No timing cohort: only specialized API/memory measurements.'), '',
          '## Historical slowdown', '',
          'Geometric mean of per-case median paired profiled/control runtime ratios (lower is better). L = legacy, M = monitoring.', '']
    for pol in policies:
        suffix = policy_suffix(policies, pol)
        md.extend(['### ' + ' / '.join(pol), ''])
        for field, stem in [('geomean_ratio','slowdown'),('profiled_speedup','profiled-speedup')]:
            filename = stem + suffix + '.svg'
            if plot_svg(report, pol, field, output/filename):
                files.append(filename)
                md.extend([f'![{stem}]({filename})',''])
        rows = {(r['target_index'],r['python_index']):r for r in report['rows'] if r['cohort']==primary and (r['requested_backend'],r['wrap'],r['tsc'])==pol}
        for metric, heading in [('geomean_ratio','Slowdown'),('profiled_speedup','Profiled runtime speedup'),('added_speedup','Added profiling time speedup')]:
            md.extend([f'**{heading}**', '', '| Release / revision | ' + ' | '.join(p['python'] for p in report['pythons']) + ' |', '|---|'+'---:|'*len(report['pythons'])])
            for i,t in enumerate(report['targets']):
                vals=[]
                for j in range(len(report['pythons'])):
                    r=rows.get((i,j),{})
                    v=r.get(metric)
                    vals.append(f'{v:.2f}× ({"L" if r["actual_backend"]=="legacy" else "M"})' if v is not None else '—')
                md.append('| '+label(t)+' | '+' | '.join(vals)+' |')
            md.append('')
    md.extend(['## Individual workloads', '',
               'Each plot uses only valid observations of the same workload definition. '
               "Added time is the median paired difference divided by that workload's units; "
               'negative values are retained. Units differ by workload. API operations use latency; memory uses differential RSS.', ''])
    for pol in policies:
        suffix = policy_suffix(policies, pol)
        md.extend(['### ' + ' / '.join(pol), '', '| Workload | Metric | Plots |', '|---|---|---|'])
        for name in report['config']['cases']:
            if not re.fullmatch(r'[A-Za-z0-9_-]+', name):
                raise ValueError(f'invalid workload name: {name!r}')
            links = []
            kind = next((r['measurement_kind'] for r in report['cases'] if r['case']==name), 'timing')
            fields = [('ratio', 'slowdown'), ('added_ns_per_unit', 'added-per-unit')]
            if kind == 'api':
                fields = [('profiled_ns', 'latency')]
            elif kind == 'memory':
                fields = [('retained_added_bytes', 'retained-rss'), ('peak_added_bytes', 'peak-rss'), ('released_added_bytes', 'released-rss')]
            for field, stem in fields:
                filename = f'cases/{name}-{stem}{suffix}.svg'
                if plot_svg(report, pol, field, output/filename, case=name):
                    files.append(filename)
                    links.append(f'[{stem}]({filename})')
                else:
                    links.append('—')
            md.append(f'| `{name}` | {kind} | ' + ', '.join(links) + ' |')
        md.append('')
    from .scaling import write_scaling
    files.extend(write_scaling(report, output, md))
    md.extend(['API: median operation duration against a no-op control, not a slowdown. Memory: signed median differential RSS growth in independent fresh processes, not a Python allocation count.', '', 'Speedups use the geometric mean of matched baseline/current case medians (higher is better). Baseline: `'+report['baseline']+'`. Added-time speedup is blank if any matched case has nonpositive paired median overhead. An interpreter column is descriptive across release/backend changes; do not pool columns.', '',
               '## Download data', '', '[Cohort aggregates](rollup.csv) · [All case results and status](cases.csv) · [Structured report](summary.json)', '',
               'Raw measurement paths, run IDs, exact target commits, backend/timer and cohort membership are retained in these outputs. Regenerate from the archived manifest, rather than editing generated numbers. Failure diagnostics may contain local paths; inspect before publication.', ''])
    (output/'README.md').write_text('\n'.join(md),encoding='utf8')
    write_csv(output/'rollup.csv',report['rows'])
    write_csv(output/'cases.csv',report['cases'])
    historical.atomic_json(output/'summary.json', report)
    return ['README.md','rollup.csv','cases.csv','summary.json',*files]


def add_parser(sub):
    from .cli import DEFAULT_HISTORY
    p = sub.add_parser('rollup', help='generate fixed-cohort historical aggregates and plots')
    group = p.add_mutually_exclusive_group()
    group.add_argument('--campaign', help='archived campaign ID (default: latest archive)')
    group.add_argument('--plan', type=Path, help='local campaign plan')
    group.add_argument('--all', action='store_true', help='regenerate every archived campaign separately')
    p.add_argument('--update-readme', action='store_true', help='with --publish, refresh the benchmark repository overview and data index')
    p.add_argument('--readme-campaign', help='explicit campaign ID for README figures (default: broadest valid tight-loop coverage)')
    p.add_argument('--history', type=Path, default=DEFAULT_HISTORY)
    p.add_argument('--baseline', help='exact target ref or revision for relative speedups; default first complete target per Python/policy/cohort')
    p.add_argument('--case', action='append', help='repeat to override primary cohort; family rollups always included')
    dest = p.add_mutually_exclusive_group()
    dest.add_argument('--output-dir', type=Path, help='default results/rollup/<campaign-id>')
    dest.add_argument('--publish', action='store_true', help='write generated report under data repository reports/<campaign-id>; does not commit or push')


def dispatch(args):
    from .cli import ROOT, DEFAULT_HISTORY, checked_history
    from .publication import publish_overview

    if args.update_readme and not args.publish:
        raise ValueError('--update-readme requires --publish')
    if args.readme_campaign and not args.update_readme:
        raise ValueError('--readme-campaign requires --update-readme')
    if args.update_readme and Path(args.history).resolve() != DEFAULT_HISTORY.resolve():
        raise ValueError('--update-readme requires the standard data submodule')
    if args.all:
        history = checked_history(args.history, writing=args.publish)
        manifests = [(p, historical.load_plan(p), history) for p in
                     sorted((history.parent / 'campaigns').glob('*/manifest.json'))]
        if not manifests:
            raise ValueError('no archived campaigns; run historical first')
    else:
        manifests = [resolve_manifest(args)]
    # Validate every report before writing any of them. A missing or corrupt
    # run must not produce a partial publication.
    reports = []
    for path, plan, history in manifests:
        if not re.fullmatch(r'[0-9a-f]{32}', plan['id']):
            raise ValueError('invalid campaign ID')
        if args.plan is None and path.parent.name != plan['id']:
            raise ValueError('campaign manifest directory does not match its ID')
        report = collect(plan, path, history, args.case, args.baseline)
        output = (history.parent/'reports'/plan['id'] if args.publish else
                  (args.output_dir or Path('results/rollup'))/plan['id'] if args.all else
                  args.output_dir or Path('results/rollup')/plan['id'])
        reports.append((report, output))
    if args.update_readme:
        # Select and validate the figure source before writing any reports.
        from .publication import choose_overview
        headline = choose_overview(reports, args.readme_campaign)
    for report, output in reports:
        files = write_report(report, output)
        print(f'Campaign {report["campaign_id"]}: {report["cell_counts"]}; cases: {report["case_counts"]}')
        print(f'Primary cohort: {", ".join(report["cohorts"][report["primary_cohort"]])}')
        print(f'Wrote {len(files)} files to {output}')
    if args.all and args.publish:
        from .coverage import coverage_rows, write_report as write_coverage
        records = results.historical(history)
        from .catalog import CASES
        names = {c['name'] for _, r in records for c in r['cases']} | set(CASES)
        write_coverage(history.parent/'reports'/'coverage'/'all', coverage_rows(records, names), [], [], [], names=names)
    if args.update_readme:
        publish_overview(ROOT, history.parent, headline, reports)
    if args.publish:
        print('Generated locally; review, commit and push data first, then update the benchmark checkout.')
    return 0
