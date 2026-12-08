import ast
import copy
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lpbench import cli, docker_history as d, historical, results, rollup


class DockerTests(unittest.TestCase):
    def test_worker_and_kernels_use_python36_grammar(self):
        ast.parse(d.WORKER.read_text(), feature_version=(3, 6))
        ast.parse(d.kernel_source(), feature_version=(3, 6))
        self.assertEqual(d.suite_id(), d.suite_id())
        self.assertNotEqual(d.suite_id(), cli.suite_id())
        self.assertEqual(list(d.IMAGES), [f'3.{n}' for n in range(6, 15)])

    def test_pinned_image_and_runtime_args(self):
        image = {'Id': 'sha256:base', 'RepoDigests': ['python@sha256:manifest']}
        info = {'python': '3.6.15', 'implementation': 'CPython'}
        with patch.object(d, 'image_info', return_value=image), patch.object(d, 'environment', return_value=info), redirect_stdout(StringIO()):
            py = d.resolve_python('3.6', cpuset='2')
            self.assertEqual(py['image_id'], image['Id'])
            self.assertEqual(py['image_digest'], image['RepoDigests'][0])
            d.verify_python(py)
        args = d.run_args('sha256:base', '2', {'LINE_PROFILER_TSC': '0'})
        self.assertIn('--pull=never', args)
        self.assertIn('--network', args)
        self.assertIn('none', args)
        self.assertIn('--cpuset-cpus', args)
        self.assertNotIn('--volume', args)
        self.assertEqual(args[-1], 'sha256:base')

    def test_timeout_removes_named_container(self):
        calls = []
        def simulate(args, **kw):
            calls.append(args)
            if args[0] == 'run':
                raise subprocess.TimeoutExpired(args, 1)
            return subprocess.CompletedProcess(args, 0)
        with patch.object(d, 'docker', side_effect=simulate):
            with self.assertRaises(subprocess.TimeoutExpired):
                d.run_container('sha256:base', ['python'], timeout=1)
        self.assertEqual(calls[1], ['rm', '-f', calls[0][calls[0].index('--name') + 1]])

    def test_historical_build_recipe(self):
        target = {'revision': 'test'}
        old = '[build-system]\nrequires = ["Cython", "scikit-build"]\n[tool.other]\n'
        modern = '[build-system]\nrequires = ["Cython>=3.0.3"]\n# Cython>=0.29.24\n'
        with patch.object(d.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, old)):
            recipe = d.build_recipe('.', target, '3.6')
            self.assertEqual(recipe['pip'], '21.3.1')
            self.assertIn('Cython==0.29.37', recipe['requirements'])
            self.assertIn('scikit-build==0.15.0', recipe['requirements'])
        with patch.object(d.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, modern)):
            recipe = d.build_recipe('.', target, '3.6')
            self.assertIn('Cython==3.0.12', recipe['requirements'])
            self.assertFalse(any(x.startswith('scikit-build') for x in recipe['requirements']))

    def test_plan_measure_resume_report(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            root = Path(tmp)
            repo = root / 'repo'
            repo.mkdir()
            def git(*args):
                subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True)
            git('init', '-b', 'main')
            git('config', 'user.name', 'Test')
            git('config', 'user.email', 'test@example.invalid')
            (repo / 'setup.py').write_text('# Programming Language :: Python :: 3.6\n')
            (repo / 'pyproject.toml').write_text('[build-system]\nrequires=["Cython", "scikit-build"]\n')
            git('add', '.')
            git('commit', '-m', 'test release')
            git('tag', '3.0.2')
            path = root / 'results' / 'plan.json'
            history = root / 'data' / 'runs'
            py = {'request': '3.6', 'image_id': 'sha256:base', 'image_digest': 'python@sha256:digest',
                  'environment': {'python': '3.6.15', 'execution': 'docker'}, 'cpuset': None}
            with patch.object(d, 'resolve_python', return_value=py):
                self.assertEqual(cli.main(['historical', '--docker', '--repo', str(repo), '--python', '3.6',
                                           '--plan', str(path), '--plan-only', '--record-history', str(history),
                                           '--samples', '2', '--no-head']), 0)
            plan = historical.load_plan(path)
            self.assertEqual(plan['config']['cases'], list(d.STANDARD))
            self.assertEqual(plan['targets'][0]['ref'], '3.0.2')
            self.assertEqual(plan['cells'][0]['status'], 'pending')
            self.assertIn('Cython==0.29.37', plan['cells'][0]['build_recipe']['requirements'])
            def worker(image, argv, *args, **kwargs):
                if '--probe' in argv:
                    row = {'version': '3.0.2', 'backend': 'legacy',
                           'installed_packages': ['line_profiler==3.0.2', 'Cython==0.29.37']}
                else:
                    row = {'name': argv[argv.index('--case') + 1], 'family': 'sync', 'units': 100,
                           'backend': 'legacy', 'status': 'ok',
                           'pairs': [{'control_ns': 10, 'profiled_ns': 20}] * 2}
                return subprocess.CompletedProcess(argv, 0, json.dumps(row), '')
            with patch.object(d, 'verify_python'), patch.object(d, 'build_image', return_value='sha256:built') as build, \
                 patch.object(d, 'environment', return_value=py['environment']), patch.object(d, 'run_container', side_effect=worker):
                self.assertEqual(historical.execute_plan(plan, path, False), 0)
                self.assertEqual(historical.execute_plan(plan, path, False), 0)
                self.assertEqual(build.call_count, 1)
            manifest = history.parent / 'campaigns' / plan['id'] / 'manifest.json'
            archived = historical.load_plan(manifest)
            self.assertEqual(archived['cells'][0]['status'], 'measured')
            run = results.historical(history)[0][1]
            self.assertEqual(run['target']['build_toolchain']['resolved_packages'], ['Cython==0.29.37'])
            self.assertEqual(run['target']['container_image_id'], 'sha256:built')
            report = rollup.collect(archived, manifest, history)
            self.assertEqual(report['cohorts'][report['primary_cohort']], list(d.STANDARD))
            bad = copy.deepcopy(plan)
            bad['config']['dockerfile_sha256'] = 'wrong'
            with self.assertRaisesRegex(ValueError, 'Dockerfile changed'):
                historical.verify_plan(bad)


if __name__ == '__main__':
    unittest.main()
