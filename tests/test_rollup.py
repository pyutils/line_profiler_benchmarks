import copy
import json
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree

from lpbench import historical, results, rollup
from test_historical import synthetic_run


class RollupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.history = self.root / 'runs'
        self.path = self.root / 'manifest.json'
        self.plan = {'schema_version': 1, 'kind': 'historical-campaign', 'id': 'a' * 32,
                     'created_utc': '2026-12-07T00:00:00+00:00', 'suite_id': 'suite', 'machine': 'host',
                     'config': {'cases': ['tight_loop', 'many_calls'], 'scale': 1.0, 'samples': 2, 'warmups': 0},
                     'pythons': [{'environment': {'python': '3.13.5'}}],
                     'targets': [{'ref': 'old', 'revision': '1' * 40, 'commit_date': '2025-01-01'},
                                 {'ref': 'new', 'revision': '2' * 40, 'commit_date': '2026-01-01'}],
                     'cells': []}
        for i in range(2):
            c = {'id': str(i), 'target': i, 'python': 0, 'backend': 'auto', 'wrap': 'off', 'tsc': 'auto', 'status': 'measured', 'run_id': str(i)}
            self.plan['cells'].append(c)
            r = synthetic_run(self.plan, c)
            for k, case in enumerate(r['cases']):
                case['pairs'] = [{'control_ns': 100, 'profiled_ns': (400 if k == 0 else 900) // (i+1)}] * 2
            if i:
                r['config']['backend'] = 'monitoring'
            self.save(c, r)
        self.write_manifest()

    def save(self, cell, run):
        path = self.history / f'{cell["id"]}.json'
        results.dump(run, path)
        cell['history_path'] = path.name
        cell['counts'] = {s: sum(c['status'] == s for c in run['cases']) for s in ('ok', 'error', 'invalid', 'skipped')}

    def write_manifest(self):
        historical.atomic_json(self.path, self.plan)

    def collect(self, **kw):
        return rollup.collect(self.plan, self.path, self.history, **kw)

    def core(self, report):
        return [r for r in report['rows'] if r['cohort'] == report['primary_cohort']]

    def test_fixed_geomean_and_matched_speedup(self):
        a, b = self.core(self.collect(baseline='old'))
        self.assertAlmostEqual(a['geomean_ratio'], 6)
        self.assertAlmostEqual(b['geomean_ratio'], 3)
        self.assertAlmostEqual(b['profiled_speedup'], 2)
        self.assertAlmostEqual(b['normalized_speedup'], 2)
        self.assertEqual(b['comparison_status'], 'descriptive-backend-change')
        self.assertEqual(b['baseline_backend'], 'legacy')
        self.assertEqual(b['actual_backend'], 'monitoring')

    def test_invalid_case_never_silently_changes_denominator(self):
        cell = self.plan['cells'][1]
        r = results.read_run(self.history / cell['history_path'])
        r['cases'][1].update(status='invalid', reason='bad hits', pairs=[])
        self.save(cell, r)
        self.write_manifest()
        report = self.collect()
        a,b = self.core(report)
        self.assertEqual(b['status'], 'incomplete')
        self.assertEqual(b['valid'], 1)
        self.assertNotIn('geomean_ratio', b)
        self.assertEqual(b['missing_cases'], ['many_calls'])
        self.assertEqual(report['case_counts'], {'ok': 3, 'invalid': 1})
        self.assertAlmostEqual(self.core(self.collect(requested=['tight_loop']))[1]['geomean_ratio'], 2)

    def test_incompatible_case_signature(self):
        cell = self.plan['cells'][1]
        r = results.read_run(self.history / cell['history_path'])
        r['cases'][0]['units'] = 999
        self.save(cell,r)
        self.write_manifest()
        self.assertTrue(all(x['status']=='incompatible-case' for x in self.core(self.collect())))

    def test_pending_and_explicit_baseline(self):
        self.plan['cells'][0]['status'] = 'pending'
        self.write_manifest()
        a,b = self.core(self.collect(baseline='old'))
        self.assertEqual(a['status'], 'pending')
        self.assertNotIn('profiled_speedup', b)
        self.assertAlmostEqual(self.core(self.collect())[1]['profiled_speedup'], 1)

    def test_reject_wrong_run_metadata(self):
        cell = self.plan['cells'][0]
        r = results.read_run(self.history / cell['history_path'])
        r['machine'] = 'elsewhere'
        self.save(cell, r)
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, 'does not match cell'):
            self.collect()

    def test_output_and_repeatability(self):
        output = self.root/'report'
        report = self.collect()
        files = rollup.write_report(report, output)
        self.assertIn('slowdown.svg', files)
        self.assertIn('profiled-speedup.svg', files)
        self.assertIn('cases/tight_loop-added-per-unit.svg', files)
        self.assertIn('cases/many_calls-slowdown.svg', files)
        for filename in files:
            self.assertTrue((output/filename).is_file())
        for filename in ['slowdown.svg','profiled-speedup.svg']:
            ElementTree.parse(output/filename)
        before = {f:(output/f).read_bytes() for f in files}
        rollup.write_report(self.collect(), output)
        self.assertEqual(before, {f:(output/f).read_bytes() for f in files})


if __name__ == '__main__':
    unittest.main()
