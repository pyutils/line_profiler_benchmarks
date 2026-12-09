"""Archive-wide coverage and matched per-workload statistics for partial suites.

No imputation. No pooling of raw wall times. Pair within a campaign and exact
measurement environment, then reduce repeated campaigns per machine label.
"""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
from statistics import median, quantiles

from . import historical, results, rollup
from .catalog import CASES, SUITES, select
from .cross_machine import stable, check_revision


def coverage_rows(records, names):
    groups = defaultdict(list)
    seen = set()
    for path, run in records:
        if run['run_id'] in seen:
            raise ValueError(f'duplicate archived run ID: {run["run_id"]}')
        seen.add(run['run_id'])
        for c in run['cases']:
            if c['name'] not in names:
                continue
            env, cfg = run['environment'], run['config']
            identity = dict(case=c['name'], revision=run['target']['revision'], suite_id=run['suite_id'],
                            case_id=c.get('case_id'), metric=c.get('measurement_kind', 'timing'),
                            python=env.get('python'), os=env.get('os'), architecture=env.get('architecture'),
                            free_threaded_build=env.get('free_threaded_build'), execution=cfg.get('execution', 'native'),
                            backend=cfg.get('backend'), wrap=cfg.get('wrap'), tsc=cfg.get('tsc'),
                            units=c.get('units'), scale=cfg.get('scale'), samples=cfg.get('samples'), warmups=cfg.get('warmups'),
                            fixture_version=c.get('fixture_version'), fixture_source_sha256=c.get('fixture_source_sha256'))
            # Older Docker run config may not name execution; container provenance is authoritative.
            if run['target'].get('container_image_id'):
                identity['execution'] = 'docker'
            groups[stable(identity)].append((run['machine'], c['status'], str(path), run['run_id']))
    rows=[]
    for key, observations in sorted(groups.items()):
        counts=Counter(o[1] for o in observations)
        rows.append(dict(json.loads(key), runs=len(observations), machines=len({o[0] for o in observations}),
                         valid_machines=len({o[0] for o in observations if o[1]=='ok'}),
                         machine_labels=sorted({o[0] for o in observations}), valid_machine_labels=sorted({o[0] for o in observations if o[1]=='ok'}),
                         ok=counts['ok'], invalid=counts['invalid'], error=counts['error'], skipped=counts['skipped'],
                         run_ids=sorted({o[3] for o in observations})))
    return rows


def match_reports(reports, baseline, candidate, names):
    """Single case matching permits complementary partial campaigns. Protocol
    groups remain distinct even if the selected suite names differ."""
    pairs, excluded = [], []
    seen = set()
    for report in reports:
        if report['campaign_id'] in seen:
            raise ValueError('duplicate campaign ID')
        seen.add(report['campaign_id'])
        if not {baseline,candidate}.issubset(t['revision'] for t in report['targets']):
            continue
        cfg=report['config']; by=defaultdict(dict)
        for row in report['cases']:
            if row['case'] in names and row['revision'] in (baseline,candidate):
                k=(row['case'],row['python_index'],row['requested_backend'],row['wrap'],row['tsc'])
                if row['revision'] in by[k]:
                    raise ValueError('duplicate matched row')
                by[k][row['revision']]=row
        for (case,pi,backend,wrap,tsc), rows in sorted(by.items()):
            a,b=rows.get(baseline,{}), rows.get(candidate,{})
            identity=dict(case=case, machine=report['machine'], campaign_id=report['campaign_id'],
                          python=report['pythons'][pi].get('python'), requested_backend=backend, wrap=wrap, tsc=tsc)
            if a.get('status')!='ok' or b.get('status')!='ok':
                excluded.append(dict(identity, reason='missing or nonvalid observation', before=a.get('status','missing'), after=b.get('status','missing'))); continue
            sig=lambda x: [x.get(k) for k in ('units','fixture_version','fixture_source_sha256','case_id','measurement_kind')]
            if sig(a)!=sig(b) or case in report.get('inconsistent_cases',[]):
                excluded.append(dict(identity,reason='incompatible case signature')); continue
            if a.get('toolchain') is None or a['toolchain']!=b.get('toolchain'):
                excluded.append(dict(identity,reason='missing or changed toolchain')); continue
            env=report['pythons'][pi]
            kind=a.get('measurement_kind') or 'timing'
            protocol=dict(case=case, suite_id=report['suite_id'], signature=sig(a), metric=kind,
                          execution=cfg.get('execution','native'), python=env.get('python'),
                          implementation=env.get('implementation'), free_threaded_build=env.get('free_threaded_build'),
                          requested_backend=backend, actual_backend_before=a['actual_backend'], actual_backend_after=b['actual_backend'],
                          wrap=wrap, tsc=tsc, samples=cfg['samples'], warmups=cfg['warmups'], scale=cfg['scale'])
            if protocol['execution']=='docker':
                protocol.update(docker_base=env.get('docker_base'), dockerfile_sha256=cfg.get('dockerfile_sha256'))
            if kind=='memory':
                # Signed reduction in *additional* bytes; ratios are not meaningful near zero.
                metrics={k+'_reduction': a[k]-b[k] for k in ('retained_added_bytes','peak_added_bytes','released_added_bytes')}
            elif kind=='api':
                metrics={'api_speedup':a['profiled_ns']/b['profiled_ns']}
            else:
                metrics={'profiled_speedup':a['profiled_ns']/b['profiled_ns'],
                         'normalized_speedup':a['ratio']/b['ratio'], 'control_speedup':a['control_ns']/b['control_ns']}
            pairs.append(dict(identity, protocol=protocol, environment=env, toolchain=a['toolchain'],
                              before_run=a['run_id'],after_run=b['run_id'], **metrics))
    groups=defaultdict(lambda:defaultdict(list))
    for p in pairs:
        groups[stable(p['protocol'])][p['machine']].append(p)
    summaries=[]
    for key, machines in sorted(groups.items()):
        protocol=json.loads(key); kind=protocol['metric']; hosts=[]
        metrics=('retained_added_bytes_reduction','peak_added_bytes_reduction','released_added_bytes_reduction') if kind=='memory' else ('api_speedup',) if kind=='api' else ('profiled_speedup','normalized_speedup','control_speedup')
        for machine, values in sorted(machines.items()):
            if len({stable([v['environment'],v['toolchain']]) for v in values})!=1:
                excluded.append(dict(machine=machine,protocol=protocol,reason='machine label has different environments/toolchains')); continue
            e=values[0]['environment']
            hosts.append(dict(machine=machine, os=e.get('os','unknown'), architecture=e.get('architecture','unknown'),
                              campaigns=len(values), **{m:median(v[m] for v in values) for m in metrics}))
        strata=defaultdict(list)
        for h in hosts:
            strata[(h['os'],h['architecture'])].append(h)
        if hosts:
            strata[('all observed','all observed')]=hosts
        for (os,arch), members in sorted(strata.items()):
            row=dict(protocol=protocol,case=protocol['case'],metric=kind,os=os,architecture=arch,machines=len(members),
                     machine_labels=[m['machine'] for m in members], campaigns=sum(m['campaigns'] for m in members))
            for m in metrics:
                vals=[h[m] for h in members]
                row.update({m:median(vals) if kind=='memory' else rollup.geomean(vals), m+'_min':min(vals),m+'_max':max(vals),m+'_median':median(vals)})
                if len(vals)>=4:
                    q=quantiles(vals,n=4,method='inclusive'); row[m+'_q1'],row[m+'_q3']=q[0],q[2]
            summaries.append(row)
    return pairs,summaries,excluded


def write_report(output, rows, pairs, summaries, excluded, baseline=None, candidate=None, names=None):
    output.mkdir(parents=True,exist_ok=True)
    rollup.write_csv(output/'coverage.csv', rows)
    rollup.write_csv(output/'pairs.csv', pairs)
    rollup.write_csv(output/'statistics.csv', summaries)
    names = set(names or ()) | {r['case'] for r in rows}
    historical.atomic_json(output/'summary.json',dict(kind='archive-coverage', unmeasured_cases=sorted(names - {r['case'] for r in rows}), baseline=baseline,candidate=candidate, coverage=rows,pairs=pairs,statistics=summaries,excluded=excluded))
    md=['# Benchmark archive coverage','',
        'Counts are descriptive. Missing cases are not failures. Machine labels are contributor-supplied, not verified independent hardware. '
        'Results are separated by protocol and platform; repeated campaigns within a machine contribute one median. '
        'Ratios are geometric means of host medians; memory is median signed byte reduction. '
        'Ranges and quartiles describe observed hosts, not population confidence intervals.', '',
        '| Workload | Observed machine labels | Valid labels | Protocol/revision/platform rows |', '|---|---:|---:|---:|']
    # Aggregate the coverage display without double-counting labels across groups.
    for case in sorted(names):
        subset=[r for r in rows if r['case']==case]
        md.append(f'| `{case}` | {len(set().union(*(set(r.get("machine_labels",[])) for r in subset)))} | {len(set().union(*(set(r.get("valid_machine_labels",[])) for r in subset)))} | {len(subset)} |')
    if baseline:
        md.extend(['','## Matched per-case statistics','',f'Baseline `{baseline}` → candidate `{candidate}`. '
                   f'{len(pairs)} matched campaign/case pairs; {len(excluded)} exclusions.', '',
                   '| Workload | Python | Execution | Platform | Machines | Metric | Estimate | Range |','|---|---|---|---|---:|---|---:|---:|'])
        for r in summaries:
            metric={'memory':'retained_added_bytes_reduction','api':'api_speedup','timing':'profiled_speedup'}[r['metric']]
            unit=' B' if r['metric']=='memory' else '×'
            md.append(f'| `{r["case"]}` | {r["protocol"]["python"]} | {r["protocol"]["execution"]} | {r["os"]} / {r["architecture"]} | {r["machines"]} | {metric} | {r[metric]:.3g}{unit} | {r[metric+"_min"]:.3g}–{r[metric+"_max"]:.3g}{unit} |')
    md.extend(['','[Coverage CSV](coverage.csv) · [Matched pairs CSV](pairs.csv) · [Statistics CSV](statistics.csv) · [Full protocols and exclusions](summary.json)',''])
    (output/'README.md').write_text('\n'.join(md),encoding='utf8')


def add_parser(sub):
    from .cli import DEFAULT_HISTORY
    p=sub.add_parser('coverage',help='archive-wide coverage and optional matched per-case statistics')
    p.add_argument('--history',type=Path,default=DEFAULT_HISTORY)
    p.add_argument('--suite',choices=SUITES,action='append')
    p.add_argument('--case',choices=CASES,action='append')
    p.add_argument('--baseline'); p.add_argument('--candidate')
    dest=p.add_mutually_exclusive_group(); dest.add_argument('--publish',action='store_true'); dest.add_argument('--output-dir',type=Path)


def dispatch(args):
    from .cli import checked_history
    if bool(args.baseline)!=bool(args.candidate):
        raise ValueError('specify both --baseline and --candidate, or neither')
    if args.baseline:
        check_revision(args.baseline); check_revision(args.candidate)
        if args.baseline==args.candidate:
            raise ValueError('baseline and candidate must differ')
    history=checked_history(args.history, writing=args.publish)
    names={c.name for c in select(args.case,None,args.suite)} if args.case or args.suite else None
    records=results.historical(history)
    if names is None:
        names=set(CASES) | {c['name'] for _,r in records for c in r['cases']}
    rows=coverage_rows(records,names)
    pairs,summaries,excluded=[],[],[]
    if args.baseline:
        reports=[]
        for path in sorted((history.parent/'campaigns').glob('*/manifest.json')):
            plan=historical.load_plan(path)
            if path.parent.name!=plan['id']:
                raise ValueError('campaign directory mismatch')
            if {args.baseline,args.candidate}.issubset(t['revision'] for t in plan['targets']):
                reports.append(rollup.collect(plan,path,history))
        pairs,summaries,excluded=match_reports(reports,args.baseline,args.candidate,names)
    # Use a distinct stable output for filtered studies, never overwrite global coverage.
    suffix='all' if not args.case and not args.suite else hashlib.sha256(stable(sorted(names)).encode()).hexdigest()[:12]
    if args.baseline:
        suffix=f'{args.baseline}-{args.candidate}-{suffix}'
    output=history.parent/'reports'/'coverage'/suffix if args.publish else args.output_dir or Path('results/coverage')/suffix
    write_report(output,rows,pairs,summaries,excluded,args.baseline,args.candidate,names)
    print(f'Wrote {output}: {len(rows)} coverage rows, {len(pairs)} matched pairs, {len(summaries)} statistics groups')
    return 0
