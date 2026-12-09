"""Plan, resume and report version-by-interpreter historical campaigns.

Reuse the ordinary campaign builder/runner. The manifest tracks attempts, not
synthetic benchmark records: failed builds and unsupported cells have no timing.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import itertools
import math
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

from . import results

VERSION = re.compile(r'^v?(\d+)\.(\d+)(?:\.(\d+))?$')
PY_CLASSIFIER = re.compile(r'Programming Language :: Python :: (3\.\d+)(?![\d.])')
SCHEMA = 1
DEFAULT_PLAN = Path('results/historical/plan.json')
DEFAULT_PYTHONS = ['3.10', '3.11', '3.12', '3.13', '3.14']


def version_tuple(tag):
    match = VERSION.fullmatch(tag)
    if not match:
        raise ValueError(f'expected a stable numeric release, got {tag!r}')
    return tuple(int(x or 0) for x in match.groups())


def release_tags(tags, since, through=None, all_releases=False):
    """Numeric sort; prefer the v-prefixed alias if both exist."""
    found = {}
    for tag in sorted(tags):
        if not VERSION.fullmatch(tag):
            continue
        version = version_tuple(tag)
        if version < version_tuple(since) or (through and version > version_tuple(through)):
            continue
        found[version] = tag
    if not all_releases:
        latest = {}
        for v in sorted(found):
            latest[v[:2]] = v
        found = {v: found[v] for v in latest.values()}
    return [found[v] for v in sorted(found)]


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.manifest-')
    try:
        with os.fdopen(fd, 'w', encoding='utf8') as stream:
            json.dump(data, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write('\n')
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def load_plan(path):
    data = json.loads(Path(path).read_text(encoding='utf8'))
    if data.get('kind') != 'historical-campaign' or data.get('schema_version') != SCHEMA:
        raise ValueError('not a supported historical campaign manifest')
    return data


def clean_env():
    env = os.environ.copy()
    for name in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV', 'CONDA_PREFIX'):
        env.pop(name, None)
    return env


def python_environment(exe):
    from .cli import ROOT, command
    raw = command([exe, '-c', 'import json; from lpbench.cli import environment; print(json.dumps(environment()))'],
                  cwd=ROOT, env=clean_env(), capture_output=True).stdout
    return json.loads(raw)


def resolve_python(request):
    """Accept uv-style version selectors, executable names or explicit paths."""
    env = clean_env()
    exe = None
    numeric = re.fullmatch(r'3\.\d+(?:\.\d+)?', request)
    if numeric:
        uv = shutil.which('uv')
        if uv:
            p = subprocess.run([uv, 'python', 'find', '--no-project', '--no-python-downloads', request],
                               env=env, text=True, capture_output=True)
            if p.returncode == 0:
                exe = p.stdout.strip()
        if exe is None:
            exe = shutil.which('python' + request)
    else:
        exe = shutil.which(request)
        if exe is None and Path(request).is_file():
            exe = str(Path(request).absolute())
    if not exe:
        raise ValueError(f'Python {request} not found; install it first (e.g. uv python install {request})')
    # Do not resolve symlinks: a venv's executable can be a symlink to the
    # base interpreter, but the venv itself carries its own configuration.
    exe = str(Path(exe).absolute())
    info = python_environment(exe)
    if info['implementation'] != 'CPython' or version_tuple(info['python']) < (3, 10, 0):
        raise ValueError('historical harness currently requires CPython >=3.10')
    if numeric and not (info['python'] == request or info['python'].startswith(request + '.')):
        raise ValueError(f'{exe} is Python {info["python"]}, not requested {request}')
    return {'request': request, 'exe': exe, 'environment': info}


def target_info(repo, ref, kind):
    from .cli import git
    sha = git(repo, 'rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}')
    classifiers = set()
    for filename in ('pyproject.toml', 'setup.py', 'setup.cfg'):
        p = subprocess.run(['git', '-C', str(repo), 'show', f'{sha}:{filename}'],
                           text=True, capture_output=True)
        if p.returncode == 0:
            classifiers.update(PY_CLASSIFIER.findall(p.stdout))
    return {'ref': ref, 'revision': sha, 'kind': kind,
            'commit_date': git(repo, 'show', '-s', '--format=%cI', sha),
            'declared_python': sorted(classifiers, key=version_tuple)}


def plan_campaign(args):
    from .cli import git, select_cases, suite_id
    if (args.samples < 1 or args.warmups < 0 or not math.isfinite(args.scale)
            or args.scale <= 0 or not math.isfinite(args.timeout) or args.timeout <= 0):
        raise ValueError('samples/scale/timeout must be positive; warmups nonnegative')
    repo = args.repo.resolve()
    tags = git(repo, 'tag', '--list').splitlines()
    from . import docker_history
    since = args.since or ('3.0.0' if args.docker else '4.1.0')
    if args.refs_only:
        if not args.ref or args.since or args.through or args.all_releases:
            raise ValueError('--refs-only requires --ref and excludes release selection options')
        refs = [(r, 'revision') for r in args.ref]
    else:
        refs = [(r, 'release') for r in release_tags(tags, since, args.through, args.all_releases)]
        refs.extend((r, 'revision') for r in args.ref or [])
        if not args.no_head:
            refs.append(('HEAD', 'revision'))
    targets = []
    for ref, kind in refs:
        target = target_info(repo, ref, kind)
        if not any(t['revision'] == target['revision'] for t in targets):
            targets.append(target)
    if not targets:
        raise ValueError('no selected refs; fetch tags or change release filters')
    from .catalog import CASES, signatures
    names = [c.name for c in select_cases(args.case, args.family, getattr(args, 'suite', None))]
    if args.docker:
        if not args.case and not args.family and not getattr(args, 'suite', None):
            names = list(docker_history.STANDARD)
        if not set(names).issubset(docker_history.STANDARD):
            raise ValueError('Docker reference suite supports only tight_loop, many_calls, calls_unprofiled')
        if 'on' in (args.wrap or []):
            raise ValueError('Docker reference suite does not support callback wrapping')
        overrides = docker_history.image_overrides(args.docker_image)
        pythons = [docker_history.resolve_python(p, overrides, args.docker_cpuset)
                   for p in dict.fromkeys(args.python or docker_history.IMAGES)]
    else:
        if args.docker_image or args.docker_cpuset:
            raise ValueError('--docker-image/--docker-cpuset require --docker')
        pythons = [resolve_python(p) for p in dict.fromkeys(args.python or DEFAULT_PYTHONS)]
    config = {'cases': names,
              'samples': args.samples, 'warmups': args.warmups, 'scale': args.scale,
              'timeout': args.timeout, 'with_cython': not args.no_cython and not args.docker and any(CASES[n].optional for n in names),
              'installer': args.installer, 'cython_version': args.cython_version,
              'setuptools_version': args.setuptools_version, 'wheel_version': args.wheel_version}
    case_ids = signatures(names)
    if case_ids:
        config['case_ids'] = case_ids
    if args.docker:
        config['execution'] = 'docker'
        config['dockerfile_sha256'] = hashlib.sha256(docker_history.DOCKERFILE.read_bytes()).hexdigest()
        # Build recipe pins, not native installer options, govern this path.
        for k in ('installer', 'cython_version', 'setuptools_version', 'wheel_version'):
            config.pop(k)
    cells = []
    for ti, pi, backend, wrap, tsc in itertools.product(
            range(len(targets)), range(len(pythons)), dict.fromkeys(args.backend or ['auto']),
            dict.fromkeys(args.wrap or ['off']), dict.fromkeys(args.tsc or ['auto'])):
        target, py = targets[ti], pythons[pi]
        minor = '.'.join(py['environment']['python'].split('.')[:2])
        reason = None
        if backend == 'monitoring' and version_tuple(minor) < (3, 12, 0):
            reason = 'sys.monitoring requires Python >=3.12'
        elif (target['declared_python'] and minor not in target['declared_python']
              and not args.allow_undeclared_python):
            reason = 'Python minor not listed in target release classifiers (not proof of incompatibility)'
        key = [target['revision'], pi, backend, wrap, tsc]
        cell_id = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]
        cells.append({'id': cell_id, 'target': ti, 'python': pi, 'backend': backend,
                      'wrap': wrap, 'tsc': tsc, 'status': 'not-selected' if reason else 'pending',
                      **({'reason': reason} if reason else {}), 'attempts': 0})
        if args.docker and not reason:
            cells[-1]['build_recipe'] = docker_history.build_recipe(repo, target, minor)
    return {'kind': 'historical-campaign', 'schema_version': SCHEMA,
            'id': uuid.uuid4().hex, 'created_utc': datetime.now(timezone.utc).isoformat(),
            'suite_id': docker_history.suite_id() if args.docker else suite_id(), 'machine': args.machine, 'repo': str(repo),
            'config': config, 'targets': targets, 'pythons': pythons, 'cells': cells,
            'history': None if args.no_record_history else str(args.record_history.resolve())}


def verify_plan(plan):
    from .cli import suite_id
    from . import docker_history
    is_docker = plan['config'].get('execution') == 'docker'
    expected = docker_history.suite_id() if is_docker else suite_id()
    if plan['suite_id'] != expected:
        raise ValueError('workload fingerprint changed: create a new plan rather than mixing protocols')
    from .catalog import signatures
    if plan['config'].get('case_ids', {}) != signatures(plan['config']['cases']):
        raise ValueError('extended workload fingerprint changed; start a new plan')
    if 'repo' not in plan:
        raise ValueError('published manifest is read-only; resume using the local plan')
    if is_docker and plan['config']['dockerfile_sha256'] != hashlib.sha256(docker_history.DOCKERFILE.read_bytes()).hexdigest():
        raise ValueError('Dockerfile changed: create a new plan')
    for py in plan['pythons']:
        if is_docker:
            docker_history.verify_python(py)
        elif python_environment(py['exe']) != py['environment']:
            raise ValueError(f'Python/host environment changed for {py["request"]}; start a new plan')


def archive_plan(plan, history):
    """Publish a portable manifest alongside immutable raw measurement files.

    Remove local checkout/interpreter paths. Raw failure logs stay local.
    This snapshot may advance on resume, whereas measurements never change.
    """
    snapshot = json.loads(json.dumps(plan))
    snapshot.pop('repo', None)
    snapshot.pop('history', None)
    for py in snapshot['pythons']:
        py.pop('exe', None)
    for cell in snapshot['cells']:
        cell.pop('raw', None)
        cell.pop('log', None)
    atomic_json(Path(history).parent / 'campaigns' / plan['id'] / 'manifest.json', snapshot)


def record_once(run, history):
    try:
        return results.record(run, history)
    except FileExistsError:
        # Recover safely from interruption between recording and saving plan.
        matches = [p for p, r in results.historical(history) if r['run_id'] == run['run_id'] and r == run]
        if len(matches) != 1:
            raise
        return matches[0]


def accept_measurement(plan, cell, path, plan_path, history):
    data = results.read_run(path)
    target = plan['targets'][cell['target']]
    py = plan['pythons'][cell['python']]
    config = plan['config']
    if (data['target']['revision'] != target['revision'] or data['suite_id'] != plan['suite_id']
            or data['target'].get('campaign_id') != plan['id']
            or data['target'].get('provenance') != 'built-from-git'
            or data['target'].get('ref') != target['ref']
            or data['environment'] != py['environment'] or data['machine'] != plan['machine']
            or data['config']['wrap'] != cell['wrap'] or data['config']['tsc'] != cell['tsc']
            or (cell['backend'] != 'auto' and data['config']['backend'] != cell['backend'])
            or any(data['config'][k] != config[k] for k in ('samples', 'warmups', 'scale'))
            or {c['name'] for c in data['cases']} != set(config['cases'])
            or {c['name']: c['case_id'] for c in data['cases'] if 'case_id' in c} != config.get('case_ids', {})):
        raise ValueError(f'measurement does not match planned cell {cell["id"]}')
    if config.get('execution') == 'docker' and (data['target'].get('build_toolchain', {}).get('recipe') != cell['build_recipe']
            or data['target'].get('build_toolchain', {}).get('dockerfile_sha256') != config['dockerfile_sha256']
            or not data['target'].get('container_image_id') or not data['target'].get('installed_packages')):
        raise ValueError(f'Docker build provenance does not match cell {cell["id"]}')
    # Archive before the completed status is checkpointed. A crash in this
    # interval can safely recover the same immutable record.
    if history is not None:
        archive = record_once(data, history)
        cell['history_path'] = str(archive.relative_to(history))
    cell.update(status='measured', run_id=data['run_id'],
                fixture_build=data['target'].get('fixture_build'),
                raw=str(path.relative_to(plan_path.parent)),
                counts={s: sum(c['status'] == s for c in data['cases']) for s in ('ok', 'invalid', 'error', 'skipped')})
    cell.pop('reason', None)


def execute_plan(plan, plan_path, retry_failed):
    from .cli import ROOT, checked_history
    verify_plan(plan)
    if not any(c['status'] != 'not-selected' for c in plan['cells']):
        raise ValueError('no selected cells; choose other Python versions or release filters')
    history = checked_history(Path(plan['history']), writing=True) if plan['history'] else None
    def save():
        atomic_json(plan_path, plan)
        if history is not None:
            archive_plan(plan, history)
    save()
    config = plan['config']
    for i, cell in enumerate(plan['cells'], 1):
        target = plan['targets'][cell['target']]
        py = plan['pythons'][cell['python']]
        label = f'{target["ref"]} Python {py["environment"]["python"]} {cell["backend"]}/{cell["wrap"]}/{cell["tsc"]}'
        print(f'[{i}/{len(plan["cells"])}] {label}: {cell["status"]}', flush=True)
        if cell['status'] in ('not-selected', 'measured'):
            continue
        cell_dir = plan_path.parent / 'cells' / plan['id'] / cell['id']
        # A successful run may be present after a crash before the checkpoint.
        existing = sorted(cell_dir.glob('attempt-*/*.json'))
        if existing:
            if len(existing) != 1:
                raise ValueError(f'multiple uncheckpointed measurements in {cell_dir}')
            accept_measurement(plan, cell, existing[0], plan_path, history)
            save()
            continue
        if cell['status'] == 'failed' and not retry_failed:
            continue
        cell['attempts'] += 1
        attempt = cell_dir / f'attempt-{cell["attempts"]:03d}'
        attempt.mkdir(parents=True, exist_ok=True)
        log = attempt / 'campaign.log'
        cell.update(status='running', log=str(log.relative_to(plan_path.parent)))
        save()
        if config.get('execution') == 'docker':
            from . import docker_history
            with log.open('w', encoding='utf8') as stream:
                try:
                    returncode = docker_history.measure(plan, cell, attempt, stream)
                except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    print(f'Docker cell failed: {exc}', file=stream, flush=True)
                    if getattr(exc, 'stderr', None):
                        print(exc.stderr, file=stream)
                    returncode = 2
        else:
            cmd = [sys.executable, '-m', 'lpbench', 'campaign', '--repo', plan['repo'],
                   '--ref', target['revision'], '--python', py['exe'], '--machine', plan['machine'],
                   '--backend', cell['backend'], '--wrap', cell['wrap'], '--tsc', cell['tsc'],
                   '--installer', config['installer'], '--output-dir', str(attempt),
                   '--campaign-label', target['ref'], '--campaign-id', plan['id']]
            for k in ('samples', 'warmups', 'scale', 'timeout', 'cython_version', 'setuptools_version', 'wheel_version'):
                cmd.extend(['--' + k.replace('_', '-'), str(config[k])])
            for case in config['cases']:
                cmd.extend(['--case', case])
            if config['with_cython']:
                cmd.append('--with-cython')
            with log.open('w', encoding='utf8') as stream:
                proc = subprocess.run(cmd, cwd=ROOT, env=clean_env(), stdout=stream, stderr=subprocess.STDOUT)
            returncode = proc.returncode
        raw = list(attempt.glob('*.json'))
        if len(raw) == 1:
            accept_measurement(plan, cell, raw[0], plan_path, history)
            print('  ' + ', '.join(f'{k}={v}' for k, v in cell['counts'].items()), flush=True)
        elif not raw:
            cell.update(status='failed', reason=f'campaign exit {returncode}; no measurement produced')
            print(f'  {cell["reason"]}; see {log}', flush=True)
        else:
            raise ValueError(f'unexpected multiple measurements in {attempt}')
        save()
    return int(any(c['status'] == 'failed' or c.get('fixture_build') == 'failed'
                   or c.get('counts', {}).get('invalid', 0)
                   or c.get('counts', {}).get('error', 0) for c in plan['cells']))


def cell_run(cell, plan_path, history):
    if cell['status'] != 'measured':
        return None
    path = plan_path.parent / cell.get('raw', '')
    if cell.get('raw') and path.is_file():
        run = results.read_run(path)
    elif cell.get('history_path'):
        run = results.read_run(history / cell['history_path'])
    else:
        raise ValueError(f'cannot locate measurement for cell {cell["id"]}')
    if run['run_id'] != cell['run_id']:
        raise ValueError(f'run ID mismatch for cell {cell["id"]}')
    return run


def matrix_rows(plan, plan_path, history, case):
    for cell in plan['cells']:
        target = plan['targets'][cell['target']]
        py = plan['pythons'][cell['python']]['environment']
        row = {'case': case, 'ref': target['ref'], 'revision': target['revision'], 'commit_date': target['commit_date'],
               'python': py['python'], 'backend': cell['backend'], 'wrap': cell['wrap'], 'tsc': cell['tsc'],
               'status': cell['status'], 'reason': cell.get('reason', ''), 'run_id': cell.get('run_id', ''),
               'fixture_build': cell.get('fixture_build', '')}
        run = cell_run(cell, plan_path, history)
        if run:
            observation = next((c for c in run['cases'] if c['name'] == case), None)
            if observation is None:
                row['status'] = 'missing-case'
            else:
                row.update(status=observation['status'], reason=observation.get('reason', ''),
                           actual_backend=run['config']['backend'], timer=observation.get('timer', 'unknown'),
                           measurement_kind=observation.get('measurement_kind', 'timing'), case_id=observation.get('case_id'))
                summary = results.summarize(observation)
                if summary:
                    row.update(summary)
        yield row


def show_matrix(args):
    from .cli import checked_history
    from .catalog import CASES
    if args.campaign:
        history = checked_history(args.history)
        if not re.fullmatch(r'[0-9a-f]{32}', args.campaign):
            raise ValueError('campaign ID must be the full ID printed by campaigns')
        plan_path = history.parent / 'campaigns' / args.campaign / 'manifest.json'
    else:
        plan_path = args.plan.resolve()
    plan = load_plan(plan_path)
    history = Path(plan.get('history') or args.history).resolve()
    cases = plan['config']['cases'] if args.all_cases else args.case or ['tight_loop']
    rows = []
    for case in cases:
        if case not in CASES:
            raise ValueError(f'unknown case: {case}')
        rows.extend(matrix_rows(plan, plan_path, history, case))
    if args.csv:
        fields = list(dict.fromkeys(k for r in rows for k in r))
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open('w', newline='', encoding='utf8') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        print(f'Wrote {args.csv} ({len(rows)} case/cell rows)')
        if args.all_cases:
            return 0
    print(f'{plan["machine"]} | suite={plan["suite_id"][:12]}')
    print('Descriptive only; do not gate across Python versions or backend changes. L=legacy, M=monitoring.')
    labels = [(i, p['environment']['python']) for i, p in enumerate(plan['pythons'])]
    key = {'ratio': 'ratio', 'profiled': 'profiled_ns', 'control': 'control_ns', 'added': 'overhead_ns', 'added-per-unit': 'added_ns_per_unit', 'retained-rss': 'retained_added_bytes', 'peak-rss': 'peak_added_bytes', 'released-rss': 'released_added_bytes'}[args.metric]
    divisor, unit = (1, 'x') if key == 'ratio' else (1, 'ns/unit') if key == 'added_ns_per_unit' else (1, 'B') if key.endswith('_bytes') else (1e6, 'ms')
    for case in cases:
        subset = [r for r in rows if r['case'] == case]
        for backend, wrap, tsc in dict.fromkeys((r['backend'], r['wrap'], r['tsc']) for r in subset):
            print(f'\n{case} | {backend} wrap={wrap} tsc={tsc} | {args.metric}' + f' ({unit})')
            print(f'{"ref":20}' + ''.join(f'{label:>17}' for _, label in labels))
            by_cell = {(c['target'], c['python']): r for c, r in zip(plan['cells'], subset)
                       if (r['backend'], r['wrap'], r['tsc']) == (backend, wrap, tsc)}
            for ti, target in enumerate(plan['targets']):
                values = []
                for pi, _ in labels:
                    r = by_cell.get((ti, pi), {'status': 'not-planned'})
                    marker = {'legacy': 'L', 'monitoring': 'M'}.get(r.get('actual_backend'), '?')
                    values.append(f'{r[key] / divisor:.3f} {marker}' if key in r else 'n/a' if r['status']=='ok' else r['status'])
                print(f'{target["ref"][:20]:20}' + ''.join(f'{v:>17}' for v in values))
    return 0


def list_campaigns(args):
    from .cli import checked_history
    history = checked_history(args.history)
    manifests = [load_plan(p) for p in (history.parent / 'campaigns').glob('*/manifest.json')]
    for plan in sorted(manifests, key=lambda p: p['created_utc']):
        counts = {s: sum(c['status'] == s for c in plan['cells'])
                  for s in ('measured', 'failed', 'pending', 'running', 'not-selected')}
        print(f'{plan["id"]} {plan["created_utc"]} {plan["machine"]} '
              + ' '.join(f'{s}={n}' for s, n in counts.items()))
    if not manifests:
        print('No archived historical campaigns yet.')
    return 0


def add_parsers(sub, common):
    from .cli import DEFAULT_HISTORY
    from .catalog import CASES
    p = sub.add_parser('historical', help='plan and run a resumable release/Python matrix')
    common(p, matrix=True)
    p.add_argument('--repo', type=Path, default=Path('../line_profiler'))
    p.add_argument('--plan', type=Path, default=DEFAULT_PLAN)
    p.add_argument('--plan-only', action='store_true', help='resolve immutable plan without building')
    p.add_argument('--resume', action='store_true', help='reuse stored plan (selection options are not reapplied)')
    p.add_argument('--retry-failed', action='store_true', help='on resume retry cells that failed before measurement')
    p.add_argument('--since', help='oldest release (native: 4.1.0; Docker: 3.0.0)')
    p.add_argument('--docker', action='store_true', help='containerized three-case reference suite, CPython 3.6-3.14')
    p.add_argument('--docker-image', action='append', help='override base image with MINOR=IMAGE; resolved to digest')
    p.add_argument('--docker-cpuset', help='optional CPU affinity, e.g. 2 or 2-3')
    p.add_argument('--through', help='newest selected stable release')
    p.add_argument('--all-releases', action='store_true', help='include every patch release, not just latest per minor')
    p.add_argument('--ref', action='append', help='additional exact revision or tag')
    p.add_argument('--refs-only', action='store_true', help='select exactly the repeated --ref values; no release tags or implicit HEAD')
    p.add_argument('--no-head', action='store_true', help='exclude current target HEAD')
    p.add_argument('--python', action='append', help='native: version selector/executable (3.10-3.14); Docker: minor (3.6-3.14)')
    p.add_argument('--allow-undeclared-python', action='store_true', help='attempt pairs outside target classifiers')
    p.add_argument('--no-cython', action='store_true')
    p.add_argument('--installer', choices=['auto', 'uv', 'pip'], default='auto')
    p.add_argument('--cython-version', default='Cython==3.2.4')
    p.add_argument('--setuptools-version', default='setuptools==82.0.1')
    p.add_argument('--wheel-version', default='wheel==0.46.3')
    p.add_argument('--record-history', type=Path, nargs='?', const=DEFAULT_HISTORY, default=DEFAULT_HISTORY)
    p.add_argument('--no-record-history', action='store_true', help='local-only exploratory plan')
    p = sub.add_parser('matrix', help='report a historical campaign, including gaps and failures')
    p.add_argument('--plan', type=Path, default=DEFAULT_PLAN, help='local plan or published manifest')
    p.add_argument('--campaign', help='read a published campaign by ID (see campaigns)')
    p.add_argument('--history', type=Path, default=DEFAULT_HISTORY)
    p.add_argument('--case', action='append', choices=CASES, help='repeat to report cases; default tight_loop')
    p.add_argument('--all-cases', action='store_true', help='include every case in plan (CSV recommended)')
    p.add_argument('--metric', choices=['ratio', 'profiled', 'control', 'added', 'added-per-unit', 'retained-rss', 'peak-rss', 'released-rss'], default='ratio')
    p.add_argument('--csv', type=Path, help='export long-form measurements and statuses')
    p = sub.add_parser('campaigns', help='discover archived historical campaigns')
    p.add_argument('--history', type=Path, default=DEFAULT_HISTORY)


def dispatch(args):
    if args.command == 'matrix':
        return show_matrix(args)
    if args.command == 'campaigns':
        return list_campaigns(args)
    path = args.plan.resolve()
    if args.docker and args.plan == DEFAULT_PLAN:
        path = Path('results/historical-docker/plan.json').resolve()
    if args.resume:
        plan = load_plan(path)
        print(f'Resuming frozen plan {plan["id"]}; original selections retained.')
    else:
        if path.exists():
            raise ValueError(f'plan exists: {path}; use --resume or choose a new --plan')
        plan = plan_campaign(args)
        atomic_json(path, plan)
    print(f'{len(plan["targets"])} targets x {len(plan["pythons"])} interpreters: '
          f'{sum(c["status"] != "not-selected" for c in plan["cells"])} selected cells of {len(plan["cells"])}')
    print(f'Plan: {path}')
    if args.plan_only:
        return 0
    return execute_plan(plan, path, args.retry_failed)
