from pathlib import Path
import tempfile
import unittest

from lpbench import cross_machine


BASE = '1' * 40
CANDIDATE = '2' * 40


def report(machine, cid, speedup, os='Linux', python='3.13.5', execution='native'):
    cfg = {'execution': execution, 'cases': list(cross_machine.STANDARD),
           'samples': 7, 'warmups': 2, 'scale': 1.0}
    environment = {'os': os, 'architecture': 'x86_64', 'cpu': machine,
                   'python': python, 'implementation': 'CPython', 'free_threaded_build': False}
    rows = []
    for rev, elapsed in [(BASE, 1000), (CANDIDATE, 1000/speedup)]:
        for case in cfg['cases']:
            rows.append({'revision': rev, 'case': case, 'python_index': 0, 'units': 100,
                         'requested_backend': 'auto', 'wrap': 'off', 'tsc': 'auto',
                         'actual_backend': 'monitoring', 'status': 'ok', 'toolchain': {'Cython': '3.2.4'},
                         'run_id': cid+rev[:1], 'history_path': cid+rev[:1]+'.json',
                         'profiled_ns': elapsed, 'control_ns': 100, 'ratio': elapsed/100,
                         'added_ns_per_unit': (elapsed-100)/100, 'profiled_mad_relative': .01,
                         'ratio_mad_relative': .01, 'timer': 'used'})
    return {'campaign_id': cid, 'machine': machine, 'suite_id': 'suite',
            'manifest_sha256': cid, 'targets': [{'revision': r} for r in (BASE, CANDIDATE)],
            'config': cfg, 'pythons': [environment], 'cases': rows}


class CrossMachineTests(unittest.TestCase):
    def test_equal_machine_weight_and_platforms(self):
        reports = [report('a','a1',2), report('a','a2',2), report('b','b1',1,os='Windows')]
        r = cross_machine.collect(reports, BASE, CANDIDATE)
        g, = r['groups']
        self.assertEqual(g['overall']['machines'], 2)
        self.assertAlmostEqual(g['overall']['profiled_speedup'], 2**.5)
        self.assertAlmostEqual(g['overall']['normalized_speedup'], 2**.5)
        self.assertEqual([p['os'] for p in g['platforms']], ['Linux', 'Windows'])
        self.assertEqual(g['hosts'][0]['campaign_count'], 2)
        with tempfile.TemporaryDirectory() as d:
            cross_machine.write_report(r, Path(d))
            self.assertTrue((Path(d)/'summary.json').is_file())
            self.assertIn('| All observed platforms  | 2 |', (Path(d)/'README.md').read_text())

    def test_protocol_separation(self):
        r = cross_machine.collect([report('a','a1',2), report('b','b1',2,python='3.13.6'),
                                   report('c','c1',2,execution='docker')], BASE, CANDIDATE)
        self.assertEqual(len(r['groups']), 3)
        self.assertTrue(all(g['overall']['machines'] == 1 for g in r['groups']))

    def test_incomplete_cohort_and_build(self):
        a, b, c = report('a','a1',2), report('b','b1',3), report('c','c1',4)
        b['cases'][-1]['status'] = 'invalid'
        for row in c['cases']:
            if row['revision'] == CANDIDATE:
                row['toolchain'] = {'Cython': 'different'}
        r = cross_machine.collect([a,b,c], BASE, CANDIDATE)
        self.assertEqual(len(r['pairs']), 1)
        self.assertEqual(len(r['excluded']), 2)
        self.assertAlmostEqual(r['groups'][0]['overall']['profiled_speedup'], 2)

    def test_changed_machine_configuration(self):
        a, b = report('same','a1',2), report('same','a2',3)
        b['pythons'][0]['cpu'] = 'different'
        r = cross_machine.collect([a,b], BASE, CANDIDATE)
        self.assertEqual(r['groups'], [])
        self.assertEqual(len(r['excluded']), 1)

    def test_requires_immutable_revision(self):
        with self.assertRaises(ValueError):
            cross_machine.collect([], BASE, 'HEAD')


if __name__ == '__main__':
    unittest.main()
