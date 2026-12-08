import copy
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lpbench import cli, historical, results


def synthetic_run(plan, cell):
    target = plan['targets'][cell['target']]
    return {'schema_version': 1, 'kind': 'measurement', 'run_id': cell['id'],
            'timestamp_utc': '2026-12-07T00:00:00+00:00', 'suite_id': plan['suite_id'],
            'machine': plan['machine'], 'environment': plan['pythons'][cell['python']]['environment'],
            'config': {'backend': 'legacy' if cell['backend'] == 'auto' else cell['backend'],
                       'wrap': cell['wrap'], 'tsc': cell['tsc'], 'scale': plan['config']['scale'],
                       'samples': plan['config']['samples'], 'warmups': plan['config']['warmups']},
            'target': {'revision': target['revision'], 'ref': target['ref'], 'version': '4.2.0',
                       'campaign_id': plan['id'], 'provenance': 'built-from-git',
                       'fixture_build': 'not-requested'},
            'cases': [{'name': name, 'family': 'sync', 'units': 100, 'status': 'ok',
                       'pairs': [{'control_ns': 100, 'profiled_ns': 200}] * plan['config']['samples']}
                      for name in plan['config']['cases']]}


class HistoricalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.plan_path = self.root / 'results' / 'plan.json'
        self.history = self.root / 'data' / 'runs'
        self.repo = self.root / 'source'
        self.repo.mkdir()
        def git(*args):
            subprocess.run(['git', '-C', str(self.repo), *args], check=True, capture_output=True)
        git('init', '-b', 'main')
        git('config', 'user.name', 'Benchmark Test')
        git('config', 'user.email', 'test@example.invalid')
        for tag, minors in [('v4.1.2', ['3.10', '3.11']), ('v4.2.0', ['3.10', '3.13']),
                            ('v5.0.2', ['3.10', '3.13'])]:
            (self.repo / 'setup.py').write_text('\n'.join(f'# Programming Language :: Python :: {v}' for v in minors) + '\n# ' + tag)
            git('add', 'setup.py')
            git('commit', '-m', tag)
            git('tag', tag)
        self.python_info = {'3.10': {'request': '3.10', 'exe': '/example/python3.10',
                                    'environment': {'python': '3.10.19'}},
                            '3.13': {'request': '3.13', 'exe': '/example/python3.13',
                                    'environment': {'python': '3.13.5'}}}

    def create_plan(self):
        with patch('lpbench.historical.resolve_python', side_effect=self.python_info.__getitem__), redirect_stdout(StringIO()):
            code = cli.main(['historical', '--repo', str(self.repo), '--python', '3.10', '--python', '3.13',
                             '--plan', str(self.plan_path), '--plan-only', '--no-head', '--no-cython',
                             '--record-history', str(self.history), '--case', 'tight_loop', '--samples', '2'])
        self.assertEqual(code, 0)
        return historical.load_plan(self.plan_path)

    def test_release_selection(self):
        tags = ['v4.1.2', 'v4.1.10', 'v4.2.0rc1', 'v4.2.0', '4.2.0', '5.0', 'other']
        self.assertEqual(historical.release_tags(tags, '4.1'), ['v4.1.10', 'v4.2.0', '5.0'])
        self.assertEqual(historical.release_tags(tags, '4.1', '4.2', True), ['v4.1.2', 'v4.1.10', 'v4.2.0'])

    def test_plan_resolves_tags_and_excludes_undeclared(self):
        plan = self.create_plan()
        self.assertEqual([t['ref'] for t in plan['targets']], ['v4.1.2', 'v4.2.0', 'v5.0.2'])
        self.assertEqual(len(plan['cells']), 6)
        self.assertEqual([c['status'] for c in plan['cells']], ['pending', 'not-selected'] + ['pending'] * 4)
        self.assertTrue(all(len(t['revision']) == 40 for t in plan['targets']))
        self.assertEqual(plan['config']['cases'], ['tight_loop'])

    def test_refs_only_campaign(self):
        with patch('lpbench.historical.resolve_python', side_effect=self.python_info.__getitem__), redirect_stdout(StringIO()):
            code = cli.main(['historical', '--repo', str(self.repo), '--python', '3.10',
                             '--plan', str(self.plan_path), '--plan-only', '--refs-only',
                             '--ref', 'v4.1.2', '--ref', 'v5.0.2', '--no-record-history',
                             '--no-cython', '--case', 'tight_loop'])
        self.assertEqual(code, 0)
        self.assertEqual([t['ref'] for t in historical.load_plan(self.plan_path)['targets']], ['v4.1.2', 'v5.0.2'])

    def test_resume_failure_and_archive(self):
        plan = self.create_plan()
        first = plan['cells'][0]
        failed = plan['cells'][2]
        calls = []
        def simulate(cmd, **kwargs):
            attempt = Path(cmd[cmd.index('--output-dir') + 1])
            cell = next(c for c in plan['cells'] if c['id'] == attempt.parent.name)
            calls.append(cell['id'])
            if cell['id'] == failed['id'] and calls.count(cell['id']) == 1:
                return subprocess.CompletedProcess(cmd, 2)
            results.dump(synthetic_run(plan, cell), attempt / 'run.json')
            return subprocess.CompletedProcess(cmd, 0)
        with patch('lpbench.historical.verify_plan'), patch('lpbench.historical.subprocess.run', side_effect=simulate), redirect_stdout(StringIO()):
            self.assertEqual(historical.execute_plan(plan, self.plan_path, False), 1)
            self.assertEqual(first['status'], 'measured')
            self.assertEqual(failed['status'], 'failed')
            self.assertEqual(len(calls), 5)
            self.assertEqual(len(results.historical(self.history)), 4)
            self.assertEqual(historical.execute_plan(plan, self.plan_path, False), 1)
            self.assertEqual(len(calls), 5)
            self.assertEqual(historical.execute_plan(plan, self.plan_path, True), 0)
            self.assertEqual(len(calls), 6)
            self.assertEqual(failed['attempts'], 2)
        manifest = self.history.parent / 'campaigns' / plan['id'] / 'manifest.json'
        archived = historical.load_plan(manifest)
        self.assertNotIn('repo', archived)
        self.assertNotIn('exe', archived['pythons'][0])
        self.assertNotIn('raw', archived['cells'][0])
        self.assertEqual(len(results.historical(self.history)), 5)
        rows = list(historical.matrix_rows(archived, manifest, self.history, 'tight_loop'))
        self.assertEqual(rows[0]['ratio'], 2)
        self.assertEqual(rows[1]['status'], 'not-selected')
        with redirect_stdout(StringIO()):
            self.assertEqual(cli.main(['matrix', '--history', str(self.history), '--campaign', plan['id'],
                                       '--all-cases', '--csv', str(self.root / 'matrix.csv')]), 0)
        self.assertIn('actual_backend', (self.root / 'matrix.csv').read_text())

    def test_recover_record_after_checkpoint_interruption(self):
        plan = self.create_plan()
        cell = plan['cells'][0]
        path = self.plan_path.parent / 'cells' / plan['id'] / cell['id'] / 'attempt-001' / 'raw.json'
        run = synthetic_run(plan, cell)
        results.dump(run, path)
        # A crash after archiving but before checkpointing must not duplicate.
        results.record(run, self.history)
        historical.accept_measurement(plan, cell, path, self.plan_path, self.history)
        self.assertEqual(cell['status'], 'measured')
        self.assertEqual(len(results.historical(self.history)), 1)
        other = copy.deepcopy(run)
        other['target']['campaign_id'] = 'wrong'
        results.dump(other, path)
        with self.assertRaisesRegex(ValueError, 'does not match planned cell'):
            historical.accept_measurement(plan, cell, path, self.plan_path, self.history)

    def test_uninitialized_default_archive_is_not_created(self):
        with patch.object(cli, 'DATA_ROOT', self.root / 'not-cloned'), patch.object(cli, 'DEFAULT_HISTORY', self.root / 'not-cloned' / 'runs'):
            with self.assertRaisesRegex(ValueError, 'submodule is not initialized'):
                cli.checked_history(cli.DEFAULT_HISTORY)
            self.assertFalse(cli.DATA_ROOT.exists())
            self.assertEqual(cli.checked_history(self.history), self.history)


if __name__ == '__main__':
    unittest.main()
