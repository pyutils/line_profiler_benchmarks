import copy
import tempfile
import unittest
from pathlib import Path

from lpbench import results
from lpbench.cli import select_cases, settings_env


def sample(control=100, profiled=200, rev='a', timestamp='2026-01-01T00:00:00+00:00'):
    return {'schema_version': 1, 'kind': 'measurement', 'run_id': rev,
            'timestamp_utc': timestamp, 'suite_id': 'test', 'machine': 'host',
            'environment': {'python': '3.13.5'}, 'config': {'backend': 'monitoring', 'wrap': 'off', 'tsc': 'auto', 'scale': 1, 'samples': 3, 'warmups': 1},
            'target': {'revision': rev, 'version': '5.1.0'},
            'cases': [{'name': 'tight_loop', 'family': 'sync', 'units': 100, 'status': 'ok',
                       'backend': 'monitoring', 'pairs': [{'control_ns': control, 'profiled_ns': profiled}] * 3}]}


class ResultTests(unittest.TestCase):
    def test_summary(self):
        s = results.summarize(sample()['cases'][0])
        self.assertEqual(s['ratio'], 2)
        self.assertEqual(s['overhead_ns'], 100)
        self.assertEqual(s['ratio_mad_relative'], 0)

    def test_regression_and_improvement(self):
        self.assertEqual(results.compare(sample(), sample(profiled=250))[0]['verdict'], 'regression')
        self.assertEqual(results.compare(sample(), sample(profiled=150))[0]['verdict'], 'improvement')
        self.assertEqual(results.compare(sample(), sample(profiled=205))[0]['verdict'], 'within-noise')

    def test_control_drift(self):
        self.assertEqual(results.compare(sample(), sample(control=125, profiled=250))[0]['verdict'], 'investigate')
        self.assertEqual(results.compare(sample(), sample(control=80, profiled=200))[0]['verdict'], 'investigate')

    def test_invalid_and_incomplete(self):
        a = sample()
        b = sample()
        b['cases'][0]['status'] = 'invalid'
        self.assertIsNone(results.summarize(b['cases'][0]))
        self.assertEqual(results.compare(a, b)[0]['verdict'], 'correctness-regression')
        self.assertEqual(results.compare(b, a)[0]['verdict'], 'incomplete')
        b['cases'][0]['name'] = 'other'
        self.assertEqual(len(results.compare(a, b)), 2)

    def test_incompatible(self):
        a = sample()
        b = copy.deepcopy(a)
        b['environment']['python'] = '3.14.0'
        b['config']['wrap'] = 'on'
        b['suite_id'] = 'changed'
        self.assertEqual(set(results.compatibility(a, b)), {'suite_id', 'environment', 'config.wrap'})
        b['cases'][0]['units'] = 200
        self.assertEqual(results.compare(a, b)[0]['verdict'], 'incompatible-case')

    def test_validation(self):
        a = sample()
        a['cases'][0]['pairs'][0]['control_ns'] = 0
        with self.assertRaises(ValueError):
            results.validate(a)
        with self.assertRaises(ValueError):
            results.validate({'kind': 'reported'})

    def test_record_and_baseline(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            a = sample()
            path = results.record(a, root)
            self.assertEqual(results.read_run(path), a)
            with self.assertRaises(FileExistsError):
                results.record(a, root)
            candidate = sample(rev='b', timestamp='2026-01-02T00:00:00+00:00')
            results.record(candidate, root)
            self.assertEqual(results.latest_compatible(root, candidate)[0], path)
            self.assertEqual(len(results.historical(root)), 2)

    def test_explicit_baseline_can_select_backfilled_revision(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            older_release = sample(rev='old', timestamp='2026-12-08T00:00:00+00:00')
            older_release['target']['ref'] = 'v4.2.0'
            path = results.record(older_release, root)
            candidate = sample(rev='new', timestamp='2026-12-07T00:00:00+00:00')
            self.assertEqual(results.latest_compatible(root, candidate, baseline='v4.2.0')[0], path)
            self.assertEqual(results.latest_compatible(root, candidate, baseline='old')[0], path)
            with self.assertRaises(ValueError):
                results.latest_compatible(root, candidate)

    def test_selection_and_env(self):
        self.assertEqual([c.name for c in select_cases(['tight_loop'], [])], ['tight_loop'])
        self.assertEqual(len(select_cases(None, None)), 20)
        env = settings_env('legacy', 'off', 'on')
        self.assertEqual(env['LINE_PROFILER_CORE'], 'legacy')
        self.assertEqual(env['LINE_PROFILER_TSC'], '0')
        self.assertEqual(env['LINE_PROFILER_WRAP_TRACE'], '1')
        self.assertNotIn('_LINE_PROFILER_CLOCKSOURCE_FILE', env)


if __name__ == '__main__':
    unittest.main()
