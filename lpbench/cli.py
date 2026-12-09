"""The public CLI. Use `python -m lpbench --help` from the repository root."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import uuid

from . import __version__
from . import results
from .catalog import CASES, EXTRA, SUITES, select, signatures

ROOT = Path(__file__).resolve().parent.parent
DATA_ROOT = ROOT / 'submodules' / 'line_profiler_benchmarks_data'
DEFAULT_HISTORY = DATA_ROOT / 'runs'


def checked_history(path, writing=False):
    path = Path(path).resolve()
    if path == DEFAULT_HISTORY.resolve() and not (DATA_ROOT / '.git').exists():
        raise ValueError('benchmark data submodule is not initialized; run '
                         'python -m lpbench data init from the checkout')
    if writing and path == DEFAULT_HISTORY.resolve():
        from . import data
        # Auto-attach a detached checkout before recording, but respect an
        # intentionally selected contribution branch. No network access.
        if data.branch(DATA_ROOT) in ('', 'main'):
            data.init(ROOT)
    return path


def suite_id():
    digest = hashlib.sha256()
    for name in ('lpbench/workloads.py', 'lpbench/worker.py', 'lpbench/compat.py',
                 'cython_fixture/lpbench_cython/kernels.pyx',
                 'cython_fixture/setup.py', 'cython_fixture/pyproject.toml'):
        path = ROOT / name
        digest.update(name.encode())
        # Non-editable wheel installations may not ship the fixture sources.
        digest.update(path.read_bytes() if path.is_file() else b'<not shipped>')
    return digest.hexdigest()


def command(args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def git(repo, *args):
    return command(['git', '-C', str(repo), *args], capture_output=True).stdout.strip()


def environment():
    cpu = platform.processor() or 'unknown'
    try:
        for line in Path('/proc/cpuinfo').read_text().splitlines():
            if line.startswith('model name'):
                cpu = line.partition(':')[2].strip()
                break
    except OSError:
        pass
    try:
        affinity = sorted(os.sched_getaffinity(0))
    except AttributeError:
        affinity = None
    try:
        governor = Path('/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor').read_text().strip()
    except OSError:
        governor = None
    return {'python': platform.python_version(), 'implementation': platform.python_implementation(),
            'python_build': list(platform.python_build()), 'compiler': platform.python_compiler(),
            'free_threaded_build': bool(sysconfig.get_config_var('Py_GIL_DISABLED')),
            'os': platform.system(), 'kernel': platform.release(), 'architecture': platform.machine(),
            'cpu': cpu, 'logical_cpu_count': os.cpu_count(), 'affinity': affinity, 'cpu_governor': governor}


def settings_env(backend, tsc, wrap):
    env = os.environ.copy()
    for k in ('LINE_PROFILER_CORE', 'LINE_PROFILER_TSC', 'LINE_PROFILER_WRAP_TRACE',
              'LINE_PROFILER_SET_FRAME_LOCAL_TRACE', '_LINE_PROFILER_CLOCKSOURCE_FILE',
              'LINE_PROFILER_DEBUG', 'LINE_PROFILER_NO_EXEC', 'LINE_PROFILER_STATIC_ANALYSIS'):
        env.pop(k, None)
    if backend != 'auto':
        env['LINE_PROFILER_CORE'] = 'legacy' if backend == 'legacy' else 'new'
    env['LINE_PROFILER_TSC'] = '0' if tsc == 'off' else '1'
    env['LINE_PROFILER_WRAP_TRACE'] = '1' if wrap == 'on' else '0'
    env['LINE_PROFILER_SET_FRAME_LOCAL_TRACE'] = '0'
    env['PYTHONHASHSEED'] = '0'
    return env


def select_cases(names, families, suites=None):
    return select(names, families, suites)


def run(args):
    if args.samples < 1 or args.warmups < 0 or not math.isfinite(args.scale) or args.scale <= 0 or args.timeout <= 0:
        raise ValueError('samples/scale/timeout must be positive; warmups nonnegative')
    if args.backend == 'monitoring' and not hasattr(sys, 'monitoring'):
        raise ValueError('monitoring requires Python 3.12+')
    env = settings_env(args.backend, args.tsc, args.wrap)
    # Ask the selected environment which backend is actually active, rather than
    # importing the profiler with the parent process's arbitrary environment.
    probe = command([sys.executable, '-c',
                     'import json; from lpbench.compat import capabilities; '
                     'print(json.dumps(capabilities()))'],
                    env=env, capture_output=True)
    target = json.loads(probe.stdout)
    if args.backend != 'auto' and target['backend'] != args.backend:
        raise ValueError(f'requested backend {args.backend} not selected by installed profiler')
    if args.wrap == 'on' and not target['wrap_supported']:
        raise ValueError('installed line_profiler does not support wrap_trace')
    target['revision'] = args.revision or f'release:{target["version"]}'
    # A revision supplied by the caller is an assertion; campaign resolves it
    # and builds that exact tree. Direct runs are not falsely labeled verified.
    target['provenance'] = 'built-from-git' if args.built_from_git else 'caller-supplied' if args.revision else 'installed-version'
    if args.build_toolchain:
        target['build_toolchain'] = json.loads(args.build_toolchain)
    if args.target_metadata:
        metadata = json.loads(args.target_metadata)
        if set(metadata) - {'ref', 'commit_date', 'campaign_id', 'fixture_build'}:
            raise ValueError('unexpected campaign metadata field')
        target.update(metadata)
    now = datetime.now(timezone.utc)
    data = {'schema_version': results.SCHEMA, 'kind': 'measurement', 'run_id': uuid.uuid4().hex,
            'timestamp_utc': now.isoformat(), 'suite_id': suite_id(), 'suite_version': __version__,
            'machine': args.machine, 'environment': environment(),
            'config': {'backend': target['backend'], 'wrap': args.wrap, 'tsc': args.tsc,
                       'scale': args.scale, 'samples': args.samples, 'warmups': args.warmups},
            'target': target, 'cases': []}
    selected = select_cases(args.case, args.family, getattr(args, 'suite', None))
    ids = signatures(c.name for c in selected)
    for case in selected:
        worker = 'lpbench.advanced_worker' if case.name in EXTRA else 'lpbench.worker'
        cmd = [sys.executable, '-m', worker, '--case', case.name,
               '--samples', str(args.samples), '--warmups', str(args.warmups), '--scale', str(args.scale)]
        if args.wrap == 'on':
            cmd.append('--wrap')
        try:
            proc = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=args.timeout)
            if proc.returncode:
                raise RuntimeError(f'worker exit {proc.returncode}: {proc.stderr[-3000:]}')
            row = json.loads(proc.stdout)
            if row['name'] != case.name:
                raise ValueError('worker returned unexpected case')
            if proc.stderr.strip():
                row['stderr'] = proc.stderr[-3000:]
        except (subprocess.TimeoutExpired, RuntimeError, ValueError, KeyError) as exc:
            row = {'name': case.name, 'family': case.family, 'status': 'error', 'reason': str(exc), 'pairs': []}
        if case.name in EXTRA:
            spec = EXTRA[case.name]
            row.update(case_id=ids[case.name], measurement_kind=spec.metric,
                       parameter=spec.parameter, operation=spec.operation)
        data['cases'].append(row)
        summary = results.summarize(row)
        if summary and row.get('measurement_kind') == 'memory':
            print(f'{case.name:28} {summary["retained_added_bytes"]/1024:9.2f} KiB retained RSS delta', flush=True)
        elif summary and row.get('measurement_kind') == 'api':
            print(f'{case.name:28} {summary["profiled_ns"]/1e6:9.2f} ms operation latency', flush=True)
        elif summary:
            print(f'{case.name:22} {summary["ratio"]:8.3f}x  {summary["profiled_ns"]/1e6:9.2f} ms', flush=True)
        else:
            print(f'{case.name:22} {row["status"]}: {row.get("reason", "")[:180]}', flush=True)
    path = results.dump(data, args.output)
    print(f'Wrote {path}')
    return int(any(c['status'] in ('invalid', 'error') for c in data['cases']))


def show_comparison(a, b, threshold, allow_incompatible, fail):
    mismatches = results.compatibility(a, b)
    if mismatches and not allow_incompatible:
        raise ValueError('incompatible runs: ' + ', '.join(mismatches) + '; do not use for regression gating')
    if mismatches:
        print('WARNING: incompatible runs (exploratory only): ' + ', '.join(mismatches))
    rows = results.compare(a, b, threshold)
    print(f'{a["target"]["revision"]} -> {b["target"]["revision"]}')
    print(f'{"case":22} {"old ratio":>10} {"new ratio":>10} {"ratio chg":>10} {"raw chg":>10} {"control chg":>12}  verdict')
    for r in rows:
        if 'before' in r:
            print(f'{r["name"]:22} {r["before"]["ratio"]:10.3f} {r["after"]["ratio"]:10.3f} '
                  f'{r["ratio_change"]:10.1%} {r["raw_change"]:10.1%} {r["control_change"]:12.1%}  {r["verdict"]}')
        else:
            print(f'{r["name"]:22} {r["before_status"]:>10} {r["after_status"]:>10} {"-":>10} {"-":>10} {"-":>12}  {r["verdict"]}')
    comparable = [r for r in rows if 'ratio_change' in r]
    if comparable:
        geo = math.exp(sum(math.log1p(r['ratio_change']) for r in comparable) / len(comparable))
        print(f'Geomean normalized runtime change: {geo - 1:+.1%} ({len(comparable)} comparable cases)')
    bad = {'regression', 'correctness-regression', 'incomplete', 'incompatible-case', 'specialized-metric'}
    return int(fail and (bool(mismatches) or not comparable or any(r['verdict'] in bad for r in rows)))


def campaign_environment(exe, venv, installer, env):
    """Create an isolated environment and return its Python and install command.

    uv can create and populate environments without ensurepip, including with
    uv-managed interpreters. The pip fallback is for systems without uv.
    Neither installer should infer the target from an active shell venv.
    """
    uv = shutil.which('uv') if installer != 'pip' else None
    if installer == 'uv' and uv is None:
        raise ValueError('--installer uv requires uv on PATH')
    py = str(venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))
    if uv:
        print(f'Creating campaign environment with uv ({exe})', flush=True)
        command([uv, 'venv', '--python', exe, '--no-python-downloads', str(venv)], env=env)
        install = [uv, 'pip', 'install', '--python', py, '--no-python-downloads']
    else:
        print(f'Creating campaign environment with venv/pip ({exe})', flush=True)
        try:
            command([exe, '-m', 'venv', str(venv)], env=env)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(
                'venv creation failed; the selected Python needs working ensurepip '
                'or install uv and rerun with --installer uv') from exc
        install = [py, '-m', 'pip', 'install']
    return py, install


def campaign(args):
    """Build user-selected revisions in fresh venvs and preserve each run."""
    repo = args.repo.resolve()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.record_history:
        args.record_history = checked_history(args.record_history, writing=True)
    benchmark_root = ROOT
    if not (benchmark_root / 'pyproject.toml').exists():
        raise ValueError('campaign must be run from a checkout of the benchmark repository')
    any_bad = False
    paths = {}
    for python in args.python or [sys.executable]:
        exe = shutil.which(python) or str(Path(python).resolve())
        for ref in args.ref:
            revision = git(repo, 'rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}')
            with tempfile.TemporaryDirectory(prefix='lpbench-campaign-') as tmp:
                tmp = Path(tmp)
                tree = tmp / 'source'
                venv = tmp / 'venv'
                # Do not mutate the user's existing checkout or run its hooks.
                git(repo, '-c', 'core.hooksPath=/dev/null', 'worktree', 'add', '--detach', str(tree), revision)
                try:
                    env = os.environ.copy()
                    for name in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV', 'CONDA_PREFIX'):
                        env.pop(name, None)
                    py, install = campaign_environment(exe, venv, args.installer, env)
                    # Use a shared explicit build toolchain for each revision, rather than
                    # letting isolated builds pick different dependency versions.
                    command([*install, args.cython_version, args.setuptools_version, args.wheel_version], env=env)
                    command([*install, '--no-build-isolation', str(tree)], env=env)
                    fixture_build = 'not-requested'
                    if args.with_cython:
                        fixture = tmp / 'cython_fixture'
                        shutil.copytree(benchmark_root / 'cython_fixture', fixture,
                                        ignore=shutil.ignore_patterns('build', '*.egg-info', '*.c', '*.so', '*.pyd', '__pycache__'))
                        try:
                            command([*install, '--no-build-isolation', str(fixture)], env=env)
                            fixture_build = 'installed'
                        except subprocess.CalledProcessError:
                            fixture_build = 'failed'
                            any_bad = True
                            print('Cython fixture build failed; continuing with Python cases', flush=True)
                    toolchain = command([py, '-c', 'import json, importlib.metadata as m; print(json.dumps({k:m.version(k) for k in ("Cython","setuptools","wheel")}))'], env=env, capture_output=True).stdout.strip()
                    for backend in args.backend:
                        for wrap in args.wrap:
                            for tsc in args.tsc:
                                filename = f'{revision[:12]}-{Path(exe).name}-{backend}-{wrap}-{tsc}-{uuid.uuid4().hex[:8]}.json'
                                destination = out / filename
                                cmd = [py, '-m', 'lpbench', 'run', '--revision', revision, '--built-from-git', '--build-toolchain', toolchain,
                                       '--target-metadata', json.dumps({'ref': args.campaign_label or ref,
                                            'commit_date': git(repo, 'show', '-s', '--format=%cI', revision),
                                            'fixture_build': fixture_build,
                                            **({'campaign_id': args.campaign_id} if args.campaign_id else {})}),
                                       '--machine', args.machine, '--backend', backend, '--wrap', wrap, '--tsc', tsc,
                                       '--samples', str(args.samples), '--warmups', str(args.warmups), '--scale', str(args.scale),
                                       '--timeout', str(args.timeout), '--output', str(destination)]
                                for case in select_cases(args.case, args.family, getattr(args, 'suite', None)):
                                    cmd.extend(['--case', case.name])
                                proc = subprocess.run(cmd, cwd=benchmark_root, env=env)
                                if not destination.is_file():
                                    raise RuntimeError(f'run failed before writing record: {cmd}')
                                any_bad |= bool(proc.returncode)
                                data = results.read_run(destination)
                                if args.record_history:
                                    print('Recorded:', results.record(data, args.record_history))
                                key = (python, backend, wrap, tsc)
                                if key in paths:
                                    print('\nComparison to first revision in campaign:')
                                    show_comparison(paths[key], data, args.threshold, False, False)
                                else:
                                    paths[key] = data
                finally:
                    git(repo, 'worktree', 'remove', '--force', str(tree))
    return int(any_bad)


def common(p, matrix=False):
    p.add_argument('--machine', default=platform.node() or 'local', help='stable host label (included in results; override before sharing)')
    p.add_argument('--suite', action='append', choices=SUITES, help='repeat to select suites; default standard (20 original cases)')
    p.add_argument('--case', action='append', choices=CASES, help='repeat to select individual cases')
    p.add_argument('--family', action='append', choices=sorted({c.family for c in CASES.values()}))
    for option, choices, default in [('backend', ['auto', 'legacy', 'monitoring'], 'auto'),
                                      ('wrap', ['off', 'on'], 'off'), ('tsc', ['auto', 'off'], 'auto')]:
        p.add_argument('--' + option, choices=choices, action='append' if matrix else 'store', default=None if matrix else default)
    p.add_argument('--samples', type=int, default=7)
    p.add_argument('--warmups', type=int, default=2)
    p.add_argument('--scale', type=float, default=1.0)
    p.add_argument('--timeout', type=float, default=180, help='maximum seconds per case subprocess')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='lpbench', description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    listing = sub.add_parser('list', help='list benchmark cases or named suites')
    listing.add_argument('--suites', action='store_true')
    p = sub.add_parser('run', help='benchmark the installed line_profiler')
    common(p)
    p.add_argument('--revision', help='caller-supplied commit or label; defaults to installed release version')
    p.add_argument('--output', type=Path, default=Path('results/run.json'))
    p.add_argument('--built-from-git', action='store_true', help=argparse.SUPPRESS)
    p.add_argument('--build-toolchain', help=argparse.SUPPRESS)
    p.add_argument('--target-metadata', help=argparse.SUPPRESS)
    p = sub.add_parser('campaign', help='build and compare git revisions in separate environments')
    common(p, matrix=True)
    p.add_argument('--repo', type=Path, default=Path('../line_profiler'))
    p.add_argument('--ref', action='append', required=True, help='repeat; first ref is the comparison baseline')
    p.add_argument('--python', action='append', help='repeat to benchmark multiple Python interpreters')
    p.add_argument('--with-cython', action='store_true')
    p.add_argument('--installer', choices=['auto', 'uv', 'pip'], default='auto',
                   help='environment installer (auto: use uv if available, else venv/pip)')
    p.add_argument('--cython-version', default='Cython==3.2.4')
    p.add_argument('--setuptools-version', default='setuptools==82.0.1')
    p.add_argument('--wheel-version', default='wheel==0.46.3')
    p.add_argument('--output-dir', type=Path, default=Path('results'))
    p.add_argument('--record-history', type=Path, nargs='?', const=DEFAULT_HISTORY)
    p.add_argument('--threshold', type=float, default=.10)
    p.add_argument('--campaign-label', help=argparse.SUPPRESS)
    p.add_argument('--campaign-id', help=argparse.SUPPRESS)
    p = sub.add_parser('compare', help='compare two raw measurement JSON files')
    p.add_argument('baseline', type=Path)
    p.add_argument('candidate', type=Path)
    p.add_argument('--allow-incompatible', action='store_true')
    p.add_argument('--threshold', type=float, default=.10)
    p.add_argument('--fail-on-regression', action='store_true')
    p = sub.add_parser('report', help='summarize one raw measurement')
    p.add_argument('measurement', type=Path)
    p = sub.add_parser('record', help='append a validated measurement to git-trackable history')
    p.add_argument('measurement', type=Path)
    p.add_argument('--history', type=Path, default=DEFAULT_HISTORY)
    p = sub.add_parser('history', help='list archived raw runs')
    p.add_argument('--history', type=Path, default=DEFAULT_HISTORY)
    p.add_argument('--machine')
    p = sub.add_parser('regress', help='compare against the latest earlier compatible historical run')
    p.add_argument('candidate', type=Path)
    p.add_argument('--baseline', help='exact historical run ID, revision SHA, or ref label; otherwise latest measured compatible run')
    p.add_argument('--history', type=Path, default=DEFAULT_HISTORY)
    p.add_argument('--threshold', type=float, default=.10)
    p.add_argument('--fail-on-regression', action='store_true')
    p = sub.add_parser('trend', help='show chronological measurements for a case, grouped by compatible environment')
    p.add_argument('case', choices=CASES)
    p.add_argument('--history', type=Path, default=DEFAULT_HISTORY)
    p.add_argument('--machine')
    from . import historical, rollup, cross_machine, coverage, data
    historical.add_parsers(sub, common)
    rollup.add_parser(sub)
    cross_machine.add_parser(sub)
    coverage.add_parser(sub)
    data.add_parser(sub)
    args = parser.parse_args(argv)
    try:
        if args.command == 'data':
            return data.dispatch(args, ROOT)
        if args.command == 'coverage':
            return coverage.dispatch(args)
        if args.command == 'compare-machines':
            return cross_machine.dispatch(args)
        if args.command == 'rollup':
            return rollup.dispatch(args)
        if args.command in ('historical', 'matrix', 'campaigns'):
            return historical.dispatch(args)
        if hasattr(args, 'history'):
            args.history = checked_history(args.history, writing=args.command == 'record')
        if args.command == 'list':
            if args.suites:
                for name, members in SUITES.items():
                    print(f'{name:15} {len(members):3} cases: ' + ', '.join(members))
                return 0
            for c in CASES.values():
                print(f'{c.name:22} {c.family:10} {c.description}' + (' [optional fixture]' if c.optional else ''))
        elif args.command == 'run':
            return run(args)
        elif args.command == 'campaign':
            args.backend = args.backend or ['auto']
            args.wrap = args.wrap or ['off']
            args.tsc = args.tsc or ['auto']
            return campaign(args)
        elif args.command == 'report':
            r = results.read_run(args.measurement)
            print(f'{r["target"]["revision"]} | {r["machine"]} | Python {r["environment"]["python"]} | {r["config"]}')
            print(f'{"case":22} {"control ms":>12} {"profiled ms":>12} {"added ms":>12} {"ratio":>9} {"MAD ratio":>10}  timer/status')
            for c in r['cases']:
                s = results.summarize(c)
                if s and c.get('measurement_kind') == 'memory':
                    print(f'{c["name"]:28} retained={s["retained_added_bytes"]} B peak={s["peak_added_bytes"]} B post-validation={s["released_added_bytes"]} B')
                elif s and c.get('measurement_kind') == 'api':
                    print(f'{c["name"]:28} API latency {s["profiled_ns"]/1e6:.3f} ms')
                elif s:
                    print(f'{c["name"]:22} {s["control_ns"]/1e6:12.3f} {s["profiled_ns"]/1e6:12.3f} '
                          f'{s["overhead_ns"]/1e6:12.3f} {s["ratio"]:9.3f} {s["ratio_mad_relative"]:10.1%}  {c.get("timer", "unknown")}')
                else:
                    reason = c.get('reason', '').strip().splitlines()
                    print(f'{c["name"]:22} {c["status"]}: {reason[-1] if reason else ""}')
        elif args.command == 'record':
            print(results.record(results.read_run(args.measurement), args.history))
        elif args.command == 'compare':
            return show_comparison(results.read_run(args.baseline), results.read_run(args.candidate),
                                   args.threshold, args.allow_incompatible, args.fail_on_regression)
        elif args.command == 'regress':
            candidate = results.read_run(args.candidate)
            path, baseline = results.latest_compatible(args.history, candidate, baseline=args.baseline)
            print(f'Baseline: {path}')
            return show_comparison(baseline, candidate, args.threshold, False, args.fail_on_regression)
        elif args.command in ('history', 'trend'):
            runs = [(p, r) for p, r in results.historical(args.history) if not args.machine or r['machine'] == args.machine]
            if args.command == 'history':
                for p, r in runs:
                    target = r['target']
                    print(f'{r["timestamp_utc"]} {r["machine"]} {target.get("ref", target["revision"][:12])} '
                          f'{r["config"]["backend"]} wrap={r["config"]["wrap"]} tsc={r["config"]["tsc"]} '
                          f'{sum(c["status"] == "ok" for c in r["cases"])}/{len(r["cases"])} ok {p}')
            else:
                groups = {}
                for path, r in runs:
                    c = next((c for c in r['cases'] if c['name'] == args.case), None)
                    if c:
                        key = json.dumps([r['suite_id'], r['machine'], r['environment'], r['config'],
                                      r['target'].get('build_toolchain'), c.get('case_id'), c.get('units')], sort_keys=True)
                        groups.setdefault(key, []).append((r, c))
                for group in groups.values():
                    r = group[0][0]
                    print(f'\n{r["machine"]} Python {r["environment"]["python"]} {r["config"]} suite={r["suite_id"][:12]}')
                    for r, c in group:
                        s = results.summarize(c)
                        if not s:
                            value = c['status']
                        elif c.get('measurement_kind') == 'memory':
                            value = f'{s["retained_added_bytes"]} B retained RSS delta'
                        elif c.get('measurement_kind') == 'api':
                            value = f'{s["profiled_ns"]/1e6:.3f} ms API latency'
                        else:
                            value = f'{s["ratio"]:.3f}x {s["profiled_ns"]/1e6:.3f} ms'
                        print(f'{r["timestamp_utc"]} {r["target"]["revision"][:12]} {value}')
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'lpbench: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
