from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from lpbench import catalog, cli, coverage, results, rollup
from test_cross_machine import BASE, CANDIDATE, report


class ExpandedTests(unittest.TestCase):
    def test_suite_selection_and_fingerprints(self):
        self.assertEqual(len(catalog.select()), 20)
        self.assertEqual([c.name for c in catalog.select(suites=['reference'])],
                         ['tight_loop', 'many_calls', 'calls_unprofiled'])
        names = [c.name for c in catalog.select(['tight_loop'], suites=['memory'])]
        self.assertEqual(len(names), 7)
        self.assertEqual(catalog.signatures(['tight_loop']), {})
        self.assertEqual(catalog.signatures(names)['memory_registered_1000'],
                         catalog.signatures(['memory_registered_1000'])['memory_registered_1000'])
        self.assertEqual(len(catalog.SUITES['full']), len(set(catalog.SUITES['full'])))

    def test_memory_metrics_and_specialized_gate(self):
        memory = {'start_rss': 100, 'start_peak': 200, 'retained_rss': 150,
                  'peak_rss': 250, 'released_rss': 120}
        control = dict(memory, retained_rss=110, peak_rss=210, released_rss=105)
        c = {'status':'ok','measurement_kind':'memory','units':100,
             'pairs':[{'profiled_ns':100,'control_ns':10,'profiled_memory':memory,'control_memory':control}]}
        s = results.summarize(c)
        self.assertEqual(s['retained_added_bytes'],40)
        self.assertEqual(s['peak_added_bytes'],40)
        self.assertEqual(s['released_added_bytes'],15)
        self.assertNotIn('ratio',s)
        api = dict(c, measurement_kind='api')
        self.assertNotIn('ratio', results.summarize(api))

    def test_partial_cohorts_equal_machine_weight(self):
        a=report('a','a1',2); a2=report('a','a2',2); b=report('b','b1',8,os='Windows')
        # b measured only tight_loop, not the other reference cases.
        b['config']['cases']=['tight_loop']; b['cases']=[r for r in b['cases'] if r['case']=='tight_loop']
        pairs,stats,excluded=coverage.match_reports([a,a2,b],BASE,CANDIDATE,{'tight_loop','many_calls'})
        overall=[r for r in stats if r['os']=='all observed']
        tight=next(r for r in overall if r['case']=='tight_loop'); many=next(r for r in overall if r['case']=='many_calls')
        self.assertEqual(tight['machines'],2)
        self.assertAlmostEqual(tight['profiled_speedup'],4)
        self.assertEqual(tight['campaigns'],3)
        self.assertEqual(many['machines'],1)
        self.assertEqual(len(pairs),5)
        self.assertEqual(excluded,[])

    def test_new_case_protocol_separation(self):
        a=report('a','a1',2); b=report('b','b1',8)
        for rep, sig in [(a,'old'),(b,'new')]:
            for r in rep['cases']:
                r.update(case_id=sig,measurement_kind='timing')
        _,stats,_=coverage.match_reports([a,b],BASE,CANDIDATE,{'tight_loop'})
        self.assertEqual(len([r for r in stats if r['os']=='all observed']),2)

    def test_api_and_memory_statistics(self):
        a=report('a','a1',2); b=report('b','b1',8)
        for rep in (a,b):
            for r in rep['cases']:
                if r['case']=='tight_loop':
                    r['measurement_kind']='api'
                elif r['case']=='many_calls':
                    r['measurement_kind']='memory'
                    for k in ('retained_added_bytes','peak_added_bytes','released_added_bytes'):
                        r[k]=500 if r['revision']==BASE else 300
        _,stats,_=coverage.match_reports([a,b],BASE,CANDIDATE,{'tight_loop','many_calls'})
        api=next(r for r in stats if r['os']=='all observed' and r['metric']=='api')
        mem=next(r for r in stats if r['os']=='all observed' and r['metric']=='memory')
        self.assertAlmostEqual(api['api_speedup'],4)
        self.assertNotIn('normalized_speedup',api)
        self.assertEqual(mem['retained_added_bytes_reduction'],200)

    def test_empty_coverage_reports_unmeasured(self):
        with tempfile.TemporaryDirectory() as tmp:
            coverage.write_report(Path(tmp),[],[],[],[],names={'tight_loop','registered_10'})
            obj=json.loads((Path(tmp)/'summary.json').read_text())
            self.assertEqual(obj['unmeasured_cases'],['registered_10','tight_loop'])
            self.assertIn('| `registered_10` | 0 | 0 | 0 |',(Path(tmp)/'README.md').read_text())

    def test_scaling_plot_and_specialized_plots(self):
        from lpbench.scaling import write_scaling
        r=report('a','a1',2)
        for i, target in enumerate(r['targets']):
            target.update(ref='target'+str(i),commit_date='2026-01-01')
        r['cases']=[dict(row,case='registered_10',family='scaling',operation='registered',parameter=10,
                         target_index=int(row['revision']==CANDIDATE)) for row in r['cases'] if row['case']=='tight_loop']
        with tempfile.TemporaryDirectory() as tmp:
            files=write_scaling(r,Path(tmp),[])
            self.assertEqual(len(files),1)
            ElementTree.parse(Path(tmp)/files[0])
