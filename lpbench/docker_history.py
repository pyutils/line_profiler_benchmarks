"""Container execution for the small, long-lived reference cohort.

The controller runs on modern Python; only the staged worker needs 3.6.
Plans pin base images by registry digest AND platform-specific image ID.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

from . import __version__, results, workloads

STANDARD = ('tight_loop', 'many_calls', 'calls_unprofiled')
IMAGES = {
    '3.6': 'python:3.6.15-buster',
    '3.7': 'python:3.7.17-bullseye',
    '3.8': 'python:3.8.20-bookworm',
    '3.9': 'python:3.9.25-bookworm',
    **{f'3.{i}': f'python:3.{i}-bookworm' for i in range(10, 15)},
}
ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / 'lpbench' / 'standard_worker.py'
DOCKERFILE = ROOT / 'docker' / 'Dockerfile'


def kernel_source():
    """Stage the exact workload functions, not a subtly different copy."""
    return ('UNITS = ' + repr({n: workloads.CASES[n].units for n in STANDARD}) + '\n\n'
            + '\n\n'.join(inspect.getsource(getattr(workloads, name)) for name in
                          ('tight', 'leaf', 'unprofiled', 'outer', 'repeat')))


def suite_id():
    return hashlib.sha256(b'lpbench-standard-docker-v1\n' + WORKER.read_bytes()
                          + kernel_source().encode()).hexdigest()


def docker(args, **kwargs):
    return subprocess.run(['docker', *args], check=True, text=True, **kwargs)


def image_info(ref):
    return json.loads(docker(['image', 'inspect', ref], capture_output=True).stdout)[0]


def image_overrides(values):
    overrides = {}
    for value in values or ():
        minor, sep, ref = value.partition('=')
        if not sep or minor not in IMAGES or not ref or minor in overrides:
            raise ValueError('--docker-image must be a unique supported minor=IMAGE')
        overrides[minor] = ref
    return overrides


def run_args(image, cpuset=None, env=None):
    # Never mount the host checkout, credentials or Docker socket; the
    # source under test was staged in the build context. No runtime network.
    args = ['run', '--rm', '--pull=never', '--network', 'none']
    if cpuset:
        args.extend(['--cpuset-cpus', cpuset])
    for k, v in (env or {}).items():
        args.extend(['-e', f'{k}={v}'])
    return args + [image]


def run_container(image, argv, cpuset=None, env=None, **kwargs):
    # Give each container a unique name so a timeout/interrupt cannot leave
    # an active benchmark running and bias subsequent measurements.
    name = 'lpbench-' + uuid.uuid4().hex
    args = run_args(image, cpuset, env)
    args[1:1] = ['--name', name]
    try:
        return docker(args + argv, **kwargs)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        try:
            docker(['rm', '-f', name], capture_output=True, timeout=30)
        except subprocess.CalledProcessError as exc:
            if 'No such container' not in (exc.stderr or ''):
                raise RuntimeError(f'could not stop benchmark container {name}') from exc
        raise


def environment(py, image=None):
    from .cli import environment as native_environment
    script = ('import json, os, platform, sysconfig\nfrom pathlib import Path\n'
              + inspect.getsource(native_environment) + '\nprint(json.dumps(environment()))')
    raw = run_container(image or py['image_id'], ['python', '-c', script], py.get('cpuset'),
                        capture_output=True, timeout=60).stdout
    info = json.loads(raw)
    info.update(docker_base=py['image_digest'], docker_base_id=py['image_id'],
                docker_cpuset=py.get('cpuset'), execution='docker')
    return info


def resolve_python(minor, overrides=None, cpuset=None):
    if minor not in IMAGES:
        raise ValueError('Docker standard suite accepts Python minors 3.6 through 3.14')
    ref = (overrides or {}).get(minor, IMAGES[minor])
    print(f'Resolving Docker Python {minor}: {ref}', flush=True)
    try:
        info = image_info(ref)
    except subprocess.CalledProcessError:
        docker(['pull', ref])
        info = image_info(ref)
    digests = info.get('RepoDigests', [])
    if '@sha256:' in ref:
        digest = ref
    elif digests:
        digest = digests[0]
    else:
        raise ValueError(f'{ref} has no registry digest; use a registry image pinned by digest')
    if image_info(digest)['Id'] != info['Id']:
        raise ValueError(f'could not pin image {ref} to its inspected ID')
    py = {'request': minor, 'image_ref': ref, 'image_digest': digest,
          'image_id': info['Id'], 'cpuset': cpuset}
    py['environment'] = environment(py)
    if (py['environment']['implementation'] != 'CPython'
            or '.'.join(py['environment']['python'].split('.')[:2]) != minor):
        raise ValueError(f'{ref} does not contain CPython {minor}')
    return py


def verify_python(py):
    try:
        info = image_info(py['image_digest'])
    except subprocess.CalledProcessError:
        docker(['pull', py['image_digest']])
        info = image_info(py['image_digest'])
    if info['Id'] != py['image_id'] or environment(py) != py['environment']:
        raise ValueError(f'pinned image/host changed for Python {py["request"]}; create a new plan')


def build_recipe(repo, target, minor):
    """Select compatible build pins based on the source's declared build system.

    Pre-4.1 tags use Cython 0.29 and older 3.x tags use scikit-build/CMake.
    Newer tags require Cython 3; use the modern toolchain where supported.
    """
    p = subprocess.run(['git', '-C', str(repo), 'show', f'{target["revision"]}:pyproject.toml'],
                       text=True, capture_output=True)
    metadata = p.stdout if p.returncode == 0 else ''
    build_system = metadata.split('[build-system]', 1)[-1].split('\n[', 1)[0]
    skbuild = 'scikit-build' in build_system
    old_cython = skbuild or '0.29.24' in '\n'.join(line for line in build_system.splitlines()
                                                    if not line.lstrip().startswith('#'))
    m = int(minor.split('.')[1])
    if m == 6:
        pip, setuptools, wheel = '21.3.1', '59.6.0', '0.37.1'
    elif m == 7:
        pip, setuptools, wheel = '24.0', '67.8.0', '0.42.0'
    elif m == 8:
        pip, setuptools, wheel = '25.0.1', '75.3.2', '0.45.1'
    elif m == 9:
        pip, setuptools, wheel = '25.0.1', '80.9.0', '0.45.1'
    else:
        pip, setuptools, wheel = '25.3', '82.0.1', '0.46.3'
    # Old Cython 0.29 does not support 3.13+. The declared release matrix
    # normally excludes these; explicitly forced cells may fail to build.
    cython = '0.29.37' if old_cython else '3.0.12' if m < 10 else '3.2.4'
    if old_cython and m >= 8:
        # Keep setuptools compatible with older setup.py/scikit-build.
        setuptools, wheel = '68.2.2', '0.41.3'
    requirements = [f'setuptools=={setuptools}', f'wheel=={wheel}', f'Cython=={cython}']
    if skbuild:
        requirements += ['scikit-build==0.15.0', 'cmake==3.22.6', 'ninja==1.11.1']
    return {'pip': pip, 'requirements': requirements}


def policy_env(cell):
    env = {'LINE_PROFILER_TSC': '0' if cell['tsc'] == 'off' else '1',
           'LINE_PROFILER_WRAP_TRACE': '0', 'LINE_PROFILER_SET_FRAME_LOCAL_TRACE': '0',
           'PYTHONHASHSEED': '0'}
    if cell['backend'] != 'auto':
        env['LINE_PROFILER_CORE'] = 'legacy' if cell['backend'] == 'legacy' else 'new'
    return env


def build_image(plan, cell, stream):
    from .historical import clean_env
    py = plan['pythons'][cell['python']]
    target = plan['targets'][cell['target']]
    recipe = cell['build_recipe']
    with tempfile.TemporaryDirectory(prefix='lpbench-docker-') as directory:
        context = Path(directory)
        subprocess.run(['git', '-C', plan['repo'], 'archive', '--format=tar',
                        '--output=' + str(context / 'source.tar'), target['revision']],
                       check=True, env=clean_env(), stdout=stream, stderr=subprocess.STDOUT)
        (context / 'Dockerfile').write_bytes(DOCKERFILE.read_bytes())
        (context / 'build-requirements.txt').write_text('\n'.join(recipe['requirements']) + '\n')
        (context / 'worker.py').write_bytes(WORKER.read_bytes())
        (context / 'kernels.py').write_text(kernel_source())
        # iidfile outside context to avoid changing the build input.
        with tempfile.TemporaryDirectory(prefix='lpbench-iid-') as tmp:
            iid = Path(tmp) / 'image-id'
            docker(['build', '--iidfile', str(iid), '--build-arg', 'BASE_IMAGE=' + py['image_digest'],
                    '--build-arg', 'PIP_VERSION=' + recipe['pip'], str(context)],
                   stdout=stream, stderr=subprocess.STDOUT)
            return image_info(iid.read_text().strip())['Id']


def measure(plan, cell, attempt, stream):
    """Build then run fresh containers for each case, archiving normal JSON."""
    py, target = plan['pythons'][cell['python']], plan['targets'][cell['target']]
    cfg = plan['config']
    image = build_image(plan, cell, stream)
    info = environment(py, image)
    if info != py['environment']:
        raise ValueError('built image runtime differs from planned Python/host')
    def worker(*argv):
        return run_container(image, ['python', '/bench/worker.py', *argv], py.get('cpuset'),
                             policy_env(cell), capture_output=True, timeout=cfg['timeout'])
    probe = worker('--probe')
    capabilities = json.loads(probe.stdout)
    backend = capabilities['backend']
    if cell['backend'] != 'auto' and cell['backend'] != backend:
        raise ValueError(f'requested {cell["backend"]}, installed release selects {backend}')
    installed = capabilities['installed_packages']
    # Preserve the entire resolved environment, but exclude the package under
    # test from compatibility checks. A release change is not a toolchain change.
    resolved = sorted(p for p in installed if not re.match(r'(?i)^line[-_]profiler(?:==|\s|@)', p))
    toolchain = {'recipe': cell['build_recipe'], 'dockerfile_sha256': cfg['dockerfile_sha256'],
                 'resolved_packages': resolved}
    run = {'schema_version': results.SCHEMA, 'kind': 'measurement', 'run_id': uuid.uuid4().hex,
           'timestamp_utc': datetime.now(timezone.utc).isoformat(), 'suite_id': plan['suite_id'],
           'suite_version': __version__, 'machine': plan['machine'], 'environment': info,
           'config': dict(backend=backend, wrap=cell['wrap'], tsc=cell['tsc'],
                          **{k: cfg[k] for k in ('scale', 'samples', 'warmups')}),
           'target': {'revision': target['revision'], 'ref': target['ref'],
                      'campaign_id': plan['id'], 'version': capabilities['version'],
                      'provenance': 'built-from-git', 'fixture_build': 'not-requested',
                      'build_toolchain': toolchain, 'container_image_id': image,
                      'installed_packages': installed}, 'cases': []}
    for case in cfg['cases']:
        try:
            proc = worker('--case', case, '--samples', str(cfg['samples']),
                          '--warmups', str(cfg['warmups']), '--scale', str(cfg['scale']))
            row = json.loads(proc.stdout)
            if row['name'] != case or row['backend'] != backend:
                raise ValueError('unexpected worker identity/backend')
            if proc.stderr.strip():
                row['stderr'] = proc.stderr[-3000:]
        except (subprocess.SubprocessError, ValueError, KeyError) as exc:
            row = {'name': case, 'family': 'sync', 'status': 'error', 'pairs': [],
                   'reason': str(exc) + '\n' + str(getattr(exc, 'stderr', '') or '')[-3000:]}
        run['cases'].append(row)
        print(f'{case}: {row["status"]}', file=stream, flush=True)
    results.dump(run, attempt / 'run.json')
    return int(any(c['status'] != 'ok' for c in run['cases']))
