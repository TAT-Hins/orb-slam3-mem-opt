"""Durable checkpoints and equal-repeat, metric-specific aggregation contracts."""
import json
from pathlib import Path
import tempfile
import unittest
from observation_repeat_study import save, summary_rows, observation_points, valid_counts, GROUPS

class RepetitionContracts(unittest.TestCase):
    def test_shared_baseline_and_approved_arms(self):
        self.assertEqual(GROUPS,('baseline','V','I','V+I','P','P+G','P+D','P+B','P+G+D+B'))
    def test_atomic_checkpoint_is_complete(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'group/state.json';save(p,dict(attempts=['r1']));save(p,dict(attempts=['r1','r2']))
            self.assertEqual(json.loads(p.read_text()),dict(attempts=['r1','r2']))
            self.assertFalse(p.with_name('state.json.pending').exists())
    def test_high_values_retained_and_eligibility_separate(self):
        def point(run,m,v,ok):return dict(group='P+G',run=run,metric=m,value=v,included=ok,unit='x')
        data=[point('r1','latency',10,True),point('r2','latency',1000,True),
              point('r1','rss',5,True),point('r2','rss',999,False),point('r1','psi',None,False)]
        result={r['metric']:r for r in summary_rows(data)}
        self.assertEqual(result['latency']['mean'],505);self.assertEqual(result['rss']['mean'],5)
        self.assertEqual(result['rss']['n'],1);self.assertEqual(result['psi']['n'],0)
        self.assertIsNone(result['psi']['mean'])
    def test_empty_failed_stream_is_unavailable_not_zero(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);(p/'profile_observations.csv').write_text('seq,kind,lost_rows\n')
            (p/'metadata.json').write_text(json.dumps(dict(host=dict(clock_ticks=100))))
            record=dict(group='V+I',run='VI_r3',repeat=3,core_reasons=['process_failure'])
            observation=dict(issues=['process_exit:-6'],stages={},tracking={},diagnostic_results=[],unfinished_scopes=[])
            result={r['metric']:r for r in observation_points(record,observation,p)}
            self.assertIsNone(result['observer__lost_rows']['value'])
            self.assertFalse(result['observer__lost_rows']['included'])
            self.assertIsNone(result['main_return__count']['value'])
            self.assertIsNone(result['observer__unfinished_scopes']['value'])
            self.assertIsNone(result['vocabulary_load__mean_ms']['value'])
            self.assertIsNone(result['vocabulary_load__operations']['value'])
            self.assertIsNone(result['map_merge__operations']['value'])

    def test_valid_unexercised_stream_has_zero_operations(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);(p/'profile_observations.csv').write_text('seq,kind,lost_rows\n1,main_return,0\n')
            (p/'metadata.json').write_text(json.dumps(dict(host=dict(clock_ticks=100))))
            record=dict(group='V',run='V_r2',repeat=2,core_reasons=[])
            observation=dict(issues=[],stages={},tracking={},diagnostic_results=[],unfinished_scopes=[])
            result={r['metric']:r for r in observation_points(record,observation,p)}
            self.assertEqual(result['map_merge__operations']['value'],0)
            self.assertTrue(result['map_merge__operations']['included'])
            self.assertIsNone(result['map_merge__mean_ms']['value'])

    def test_operation_populations_are_not_repetition_count(self):
        data=[dict(group='V',run='r'+str(i),metric='bow_p95',value=i,included=True,unit='ms') for i in range(1,6)]
        result=summary_rows(data)[0];self.assertEqual(result['n'],5);self.assertEqual(result['mean'],3)
    def test_makeup_counts_joint_quality_not_large_error(self):
        def record(run,rss_ok,ate):
            return dict(group='V',run=run,return_code=0,core_reasons=[],metrics=dict(processed_frames=3682,rss=100,ate=ate),
                        metric_reasons=dict(rss=[] if rss_ok else ['sampling_coverage'],ate=[]))
        data=[record('V_r1',True,1000),record('V_r2',False,.01),record('V_r6',True,.02)]
        self.assertEqual(valid_counts(data,['rss','ate'])['V'],2)
        self.assertEqual(valid_counts(data,['ate'])['V'],3)
        data[2]['return_code']=None;data[2]['core_reasons']=['interrupted_unknown_exit']
        self.assertEqual(valid_counts(data,['rss','ate'])['V'],1)
    def test_supplement_preserves_original_failure_in_summary(self):
        values=[dict(group='V',run='V_r'+str(i),metric='rss',value=100+i,unit='MiB',included=i!=1) for i in range(1,7)]
        s=summary_rows(values)[0]
        self.assertEqual(s['attempted'],6);self.assertEqual(s['n'],5);self.assertEqual(s['excluded_runs'],'V_r1')

if __name__=='__main__':unittest.main()
