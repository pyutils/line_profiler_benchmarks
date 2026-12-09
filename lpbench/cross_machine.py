"""Descriptive, paired comparisons across independent contributor campaigns.

Each pair is formed inside one campaign on one environment. Equal weight per
case, then equal weight per uniquely labeled machine; never pool elapsed times
or count repeated campaigns as independent hardware. This is not a gate.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
from statistics import median

from . import historical, rollup

STANDARD = ('tight_loop', 'many_calls', 'calls_unprofiled')
METRICS = ('profiled_speedup', 'normalized_speedup', 'control_speedup')


def stable(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def check_revision(value):
    if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', value):
        raise ValueError('baseline and candidate must be full immutable Git commit IDs')
    return value


def collect(reports, baseline, candidate, cases=STANDARD):
    check_revision(baseline)
    check_revision(candidate)
    if baseline == candidate:
        raise ValueError('baseline and candidate must differ')
    cases = tuple(dict.fromkeys(cases))
    if not cases:
        raise ValueError('select a nonempty fixed cohort')
    pairs, excluded = [], []
    seen = set()
    for report in reports:
        cid = report['campaign_id']
        if cid in seen:
            raise ValueError('duplicate campaign ID')
        seen.add(cid)
        targets = {t['revision'] for t in report['targets']}
        if not {baseline, candidate}.issubset(targets):
            continue
        if not set(cases).issubset(report['config']['cases']):
            excluded.append({'campaign_id': cid, 'machine': report['machine'], 'reason': 'cohort not measured'})
            continue
        if set(cases).intersection(report.get('inconsistent_cases', [])):
            excluded.append({'campaign_id': cid, 'machine': report['machine'], 'reason': 'inconsistent case signatures'})
            continue
        # Index by actual immutable revision, never by mutable labels like HEAD.
        by = defaultdict(dict)
        for row in report['cases']:
            if row['revision'] in (baseline, candidate) and row['case'] in cases:
                key = (row['python_index'], row['requested_backend'], row['wrap'], row['tsc'])
                slot = (row['revision'], row['case'])
                if slot in by[key]:
                    raise ValueError('duplicate revision/case in campaign')
                by[key][slot] = row
        for (pi, backend, wrap, tsc), rows in sorted(by.items()):
            env = report['pythons'][pi]
            identity = {'campaign_id': cid, 'machine': report['machine'], 'environment': env,
                        'requested_backend': backend, 'wrap': wrap, 'tsc': tsc}
            left = [rows.get((baseline, c), {}) for c in cases]
            right = [rows.get((candidate, c), {}) for c in cases]
            if any(r.get('status') != 'ok' for r in left + right):
                excluded.append(dict(identity, reason='incomplete or invalid cohort',
                                     before_status=[r.get('status', 'missing') for r in left],
                                     after_status=[r.get('status', 'missing') for r in right]))
                continue
            sig = lambda r: (r.get('units'), r.get('fixture_version'), r.get('fixture_source_sha256'), r.get('case_id'), r.get('measurement_kind') or 'timing')
            if any(sig(a) != sig(b) for a, b in zip(left, right)):
                excluded.append(dict(identity, reason='incompatible case signatures'))
                continue
            if any(r.get('measurement_kind', 'timing') != 'timing' for r in left+right):
                excluded.append(dict(identity, reason='specialized metric; see coverage report'))
                continue
            # Equal within-pair build toolchain; no comparison between compiler
            # dependency changes masquerading as a profiler revision change.
            if left[0].get('toolchain') is None or left[0]['toolchain'] != right[0].get('toolchain'):
                excluded.append(dict(identity, reason='missing or different build toolchain'))
                continue
            # Exact Python patch, suite, execution protocol, policy and work
            # size are kept separate. Different OS/CPU/toolchains may appear
            # in a descriptive platform-stratified study, not a strict gate.
            cfg = report['config']
            protocol = {'suite_id': report['suite_id'], 'execution': cfg.get('execution', 'native'),
                        'python': env.get('python'), 'implementation': env.get('implementation'),
                        'free_threaded_build': env.get('free_threaded_build'),
                        'requested_backend': backend, 'actual_backend_before': left[0]['actual_backend'],
                        'actual_backend_after': right[0]['actual_backend'], 'wrap': wrap, 'tsc': tsc,
                        'samples': cfg['samples'], 'warmups': cfg['warmups'], 'scale': cfg['scale'],
                        'case_signatures': {c: sig(a) for c, a in zip(cases, left)}}
            if protocol['execution'] == 'docker':
                protocol.update(docker_base=env.get('docker_base'),
                                dockerfile_sha256=cfg.get('dockerfile_sha256'))
            per_case = []
            for c, a, b in zip(cases, left, right):
                per_case.append({'case': c, 'profiled_speedup': a['profiled_ns']/b['profiled_ns'],
                                 'normalized_speedup': a['ratio']/b['ratio'],
                                 'control_speedup': a['control_ns']/b['control_ns'],
                                 'before_added_ns_per_unit': a.get('added_ns_per_unit'),
                                 'after_added_ns_per_unit': b.get('added_ns_per_unit'),
                                 'before_timer': a.get('timer'), 'after_timer': b.get('timer'),
                                 'before_profiled_mad_relative': a['profiled_mad_relative'],
                                 'after_profiled_mad_relative': b['profiled_mad_relative'],
                                 'before_ratio_mad_relative': a['ratio_mad_relative'],
                                 'after_ratio_mad_relative': b['ratio_mad_relative']})
            pairs.append(dict(identity, protocol=protocol, toolchain=left[0]['toolchain'],
                              baseline_run=left[0]['run_id'], candidate_run=right[0]['run_id'],
                              baseline_path=left[0]['history_path'], candidate_path=right[0]['history_path'],
                              manifest_sha256=report['manifest_sha256'], cases=per_case,
                              **{k: rollup.geomean(c[k] for c in per_case) for k in METRICS}))
    # A machine label denotes one independently configured host. Repeated
    # campaigns are reduced to medians; changed environments are ambiguous,
    # so do not give that label multiple votes or mix its measurements.
    grouped = defaultdict(lambda: defaultdict(list))
    for pair in pairs:
        grouped[stable(pair['protocol'])][pair['machine']].append(pair)
    groups = []
    for key, machines in sorted(grouped.items()):
        hosts = []
        for machine, values in sorted(machines.items()):
            if len({stable([v['environment'], v['toolchain']]) for v in values}) != 1:
                excluded.append({'machine': machine, 'protocol': json.loads(key),
                                 'reason': 'same label has multiple environment/toolchain configurations',
                                 'campaign_ids': sorted(v['campaign_id'] for v in values)})
                continue
            env = values[0]['environment']
            # A Docker Linux result is a container OS result, not native
            # Windows/macOS coverage, regardless of where Docker runs.
            hosts.append({'machine': machine, 'environment': env, 'toolchain': values[0]['toolchain'],
                          'campaign_ids': sorted(v['campaign_id'] for v in values),
                          'campaign_count': len(values),
                          **{k: median(v[k] for v in values) for k in METRICS}})
        if not hosts:
            continue
        def summary(h):
            return {'machines': len(h), **{k: rollup.geomean(v[k] for v in h) for k in METRICS},
                    'min_profiled_speedup': min(v['profiled_speedup'] for v in h),
                    'max_profiled_speedup': max(v['profiled_speedup'] for v in h)}
        platforms = defaultdict(list)
        for host in hosts:
            env = host['environment']
            platforms[(env.get('os', 'unknown'), env.get('architecture', 'unknown'))].append(host)
        groups.append({'protocol': json.loads(key), 'hosts': hosts, 'overall': summary(hosts),
                       'platforms': [dict(os=p[0], architecture=p[1], **summary(h)) for p,h in sorted(platforms.items())]})
    return {'schema_version': 1, 'kind': 'cross-machine-comparison',
            'baseline': baseline, 'candidate': candidate, 'cohort': list(cases),
            'pairs': pairs, 'groups': groups, 'excluded': excluded}


def write_report(report, output):
    output.mkdir(parents=True, exist_ok=True)
    md = ['# Matched cross-machine comparison', '', f'Baseline: `{report["baseline"]}`', '',
          f'Candidate: `{report["candidate"]}`', '',
          'Fixed cohort: ' + ', '.join(f'`{n}`' for n in report['cohort']) + '.', '',
          'Each pair is measured within one campaign/environment. Speedups use equal case weight (geometric mean), '
          'then median across repeat campaigns of a machine, then equal machine weight (geometric mean). '
          'No raw timings are pooled. This is descriptive, not a population estimate or regression gate. '
          'A single-machine group is not cross-machine evidence. Native and Docker protocols, Python patch '
          'versions, instrumentation policies, suite fingerprints and Docker base digests are kept separate. Different hardware/OS '
          'and compiler builds remain visible; Docker OS means the container OS, not its host OS. '
          'Timer changes under the requested policy are part of the user-visible result.', '',
          f'Matched campaign pairs: {len(report["pairs"])}. Excluded cells/campaigns/configurations: {len(report["excluded"])}.', '']
    rows = []
    for i, group in enumerate(report['groups'], 1):
        p, overall = group['protocol'], group['overall']
        md.extend([f'## Group {i}: Python {p["python"]} / {p["execution"]}', '',
                   f'Suite `{p["suite_id"]}`; policy `{p["requested_backend"]}/{p["wrap"]}/{p["tsc"]}`; '
                   f'backend `{p["actual_backend_before"]}` to `{p["actual_backend_after"]}`; '
                   f'GIL-free build `{p["free_threaded_build"]}`; scale {p["scale"]}; '
                   f'{p["samples"]} samples, {p["warmups"]} warmups.', '',
                   '| Platform | Machines | Profiled speedup | Normalized speedup | Control speedup | Range (profiled) |',
                   '|---|---:|---:|---:|---:|---:|'])
        for s in [dict(os='All observed platforms', architecture='', **overall), *group['platforms']]:
            md.append(f'| {s["os"]} {s["architecture"]} | {s["machines"]} | {s["profiled_speedup"]:.3f}× | '
                      f'{s["normalized_speedup"]:.3f}× | {s["control_speedup"]:.3f}× | '
                      f'{s["min_profiled_speedup"]:.3f}–{s["max_profiled_speedup"]:.3f}× |')
            rows.append(dict(group=i, protocol=p, **s))
        md.extend(['', '| Machine | OS / architecture | CPU | Campaigns | Profiled speedup | Normalized speedup |',
                   '|---|---|---|---:|---:|---:|'])
        for host in group['hosts']:
            env = host['environment']
            esc = lambda s: str(s).replace('|', r'\|').replace('\n', ' ')
            md.append(f'| {esc(host["machine"])} | {esc(env.get("os"))} / {esc(env.get("architecture"))} | '
                      f'{esc(env.get("cpu"))} | {host["campaign_count"]} | {host["profiled_speedup"]:.3f}× | {host["normalized_speedup"]:.3f}× |')
        if overall['machines'] == 1:
            md.extend(['', 'Only one machine contributed to this group; no cross-machine conclusion.'])
        md.append('')
    if not report['groups']:
        md.extend(['No compatible complete matched cohorts were found.', ''])
    md.extend(['[Platform aggregates (CSV)](platforms.csv) · [Matched campaigns (CSV)](pairs.csv) · '
               '[Full structured report with exclusions and per-case diagnostics](summary.json)', ''])
    (output/'README.md').write_text('\n'.join(md), encoding='utf8')
    rollup.write_csv(output/'platforms.csv', rows)
    rollup.write_csv(output/'pairs.csv', report['pairs'])
    historical.atomic_json(output/'summary.json', report)


def add_parser(sub):
    from .cli import DEFAULT_HISTORY
    p = sub.add_parser('compare-machines', help='compare matched revision speedups across contributor campaigns')
    p.add_argument('--baseline', required=True, help='full baseline Git commit ID')
    p.add_argument('--candidate', required=True, help='full candidate Git commit ID')
    from .catalog import CASES
    p.add_argument('--case', choices=CASES, action='append', help='fixed cohort; default three reference cases')
    p.add_argument('--history', type=Path, default=DEFAULT_HISTORY)
    dest = p.add_mutually_exclusive_group()
    dest.add_argument('--output-dir', type=Path)
    dest.add_argument('--publish', action='store_true', help='write a local generated report in the data repository')


def dispatch(args):
    from .cli import checked_history
    baseline, candidate = check_revision(args.baseline), check_revision(args.candidate)
    history = checked_history(args.history, writing=args.publish)
    reports = []
    for path in sorted((history.parent/'campaigns').glob('*/manifest.json')):
        plan = historical.load_plan(path)
        if path.parent.name != plan['id']:
            raise ValueError('campaign directory does not match ID')
        if {baseline, candidate}.issubset({t['revision'] for t in plan['targets']}):
            reports.append(rollup.collect(plan, path, history))
    report = collect(reports, baseline, candidate, args.case or STANDARD)
    cohort_id = hashlib.sha256(stable(report['cohort']).encode()).hexdigest()[:12]
    name = f'{baseline}-{candidate}-{cohort_id}'
    output = (history.parent/'reports'/'comparisons'/name if args.publish else
              args.output_dir or Path('results/comparisons')/name)
    write_report(report, output)
    if args.publish:
        index = ['# Matched cross-machine comparisons', '',
                 'These generated reports compare the same exact revisions using matched contributor campaigns. See each report for protocol groups and exclusions.', '',
                 '| Baseline | Candidate | Cohort | Matched pairs | Report |', '|---|---|---|---:|---|']
        for path in sorted(output.parent.glob('*/summary.json')):
            item = json.loads(path.read_text(encoding='utf8'))
            if item.get('kind') != 'cross-machine-comparison':
                continue
            index.append(f'| `{item["baseline"][:12]}` | `{item["candidate"][:12]}` | '
                         + ', '.join(f'`{c}`' for c in item['cohort'])
                         + f' | {len(item["pairs"])} | [Report]({path.parent.name}/README.md) |')
        (output.parent/'README.md').write_text('\n'.join(index)+'\n', encoding='utf8')
    print(f'Wrote {output}: {len(report["pairs"])} matched campaign pairs; {len(report["groups"])} groups; {len(report["excluded"])} exclusions')
    return 0 if report['groups'] else 1
