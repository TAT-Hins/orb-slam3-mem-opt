"""Component protocol, aggregation and metric-quality contracts (no SLAM)."""
import tempfile
import unittest
import subprocess
from pathlib import Path
from components import collect
from component_analysis import summarize, metrics_for, result_signature

class Contracts(unittest.TestCase):
    def test_disabled_hook_does_not_evaluate_arguments(self):
        include=Path(__file__).parent/'probes'
        code='#include "component_profile.h"\nint main(){int n=0; ORB_COMPONENT_CHECKPOINT("x",component_profile::count("n",++n)); return n;}\n'
        with tempfile.TemporaryDirectory() as d:
            source=Path(d)/'test.cc';source.write_text(code);exe=Path(d)/'off'
            subprocess.check_call(['/usr/bin/g++-7','-std=c++11','-DORB_KF_PROFILER=0','-I'+str(include),str(source),'-o',str(exe)])
            self.assertEqual(subprocess.call([str(exe)]),0)
    def test_failure_is_retained(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'failed'
            with self.assertRaises(RuntimeError):collect(['/bin/sh','-c','echo broken >&2; exit 3'],out,{},'index','reference',1,timeout=1)
            self.assertTrue((out/'record.json').exists());self.assertIn('broken',(out/'stderr.log').read_text())
    def test_timeout_is_retained(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'timeout'
            with self.assertRaises(RuntimeError):collect(['/bin/sleep','2'],out,{},'index','reference',1,timeout=.1)
            self.assertIn('TimeoutError',(out/'record.json').read_text())
    def test_equal_per_run_and_sample_sd(self):
        rows=[dict(case='index',mode='reference',phase='x',metric='rss',unit='MiB',value=v) for v in [10,14]]
        r=summarize(rows)[0];self.assertEqual(r['mean'],12);self.assertAlmostEqual(r['sd'],8**.5);self.assertEqual(r['n'],2)
    def test_short_phase_has_no_weighted_mean(self):
        record=dict(case='index',mode='reference',repeat=1,wait4=dict(ru_maxrss=1024,ru_utime=0,ru_stime=0),events=[dict(type='metric',phase='insert',start=1,end=1.01,seconds=.01,operations=1)])
        rows=metrics_for(record,[])
        self.assertIsNone(next(r['value'] for r in rows if r['metric']=='weighted_rss_mib'))
    def test_negative_memory_delta_is_preserved(self):
        record=dict(case='index',mode='reference',repeat=1,wait4=dict(ru_maxrss=1024,ru_utime=0,ru_stime=0),events=[dict(type='checkpoint',phase=p) for p in ['initial','filled']])
        samples=[dict(checkpoint=p,smaps_rss_kib=v,smaps_pss_kib=v) for p,v in [('initial',2048),('filled',1024)] for i in range(3)]
        rows=metrics_for(record,samples)
        self.assertEqual(next(r['value'] for r in rows if r['phase']=='filled' and r['metric']=='delta_smaps_rss_mib'),-1)
    def test_missing_workload_result_rejected(self):
        with self.assertRaises(ValueError):result_signature(dict(case='index',events=[]))
    def test_incomplete_checkpoint_rejected(self):
        record=dict(case='index',mode='compact',repeat=1,wait4=dict(ru_maxrss=1024,ru_utime=0,ru_stime=0),events=[dict(type='checkpoint',phase='filled')])
        with self.assertRaises(ValueError):metrics_for(record,[])
if __name__=='__main__':unittest.main()
