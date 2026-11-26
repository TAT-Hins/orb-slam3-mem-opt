"""Observation-only contracts: disabled arguments, resource accounting and damaged records."""
import csv,json,os,subprocess,tempfile,unittest
from pathlib import Path
from observation_analysis import analyze,sample_resources,write_csv
REPO=Path(__file__).resolve().parents[2]
class ObservationTests(unittest.TestCase):
    def test_disabled_arguments_and_unbraced_control_flow(self):
        code=r"""#include "KfProfile.h"
        int f(bool ok){if(!ok){ORB_OBS_SET(x,status,0);return 7;}return 9;}
        int main(){int n=0;ORB_OBS_SCOPE(x,"x",++n);ORB_OBS_SET(x,count,++n);
        ORB_OBS("x",++n,++n,++n,++n,++n,++n,++n);ORB_OBS_BOW(++n);ORB_OBS_INPUT(++n);
        ORB_OBS_CANDIDATES(++n);ORB_OBS_FINISH(x);return n || f(false)!=7 || f(true)!=9;}
        """
        with tempfile.TemporaryDirectory() as d:
            d=Path(d);(d/'KfExperimentConfig.h').write_text('#define ORB_KF_PROFILER 0\n')
            (d/'off.cc').write_text(code)
            subprocess.check_call(['/usr/bin/g++-7','-std=c++11','-I'+str(d),'-I'+str(REPO/'include'),str(d/'off.cc'),'-o',str(d/'off')])
            self.assertEqual(subprocess.call([str(d/'off')]),0)
    def test_resource_counters_are_available_and_nondecreasing(self):
        a=sample_resources(os.getpid());b=sample_resources(os.getpid())
        self.assertNotIn('stat:',a['status']);self.assertNotIn('io:',a['status'])
        if a['memory_psi_some_us']=='':self.assertIn('psi:',a['status'])
        for k in ('sample_s','user_ticks','system_ticks','minor_faults','major_faults','rchar','read_bytes','syscr'):
            self.assertGreaterEqual(float(b[k]),float(a[k]))
    def test_heterogeneous_stage_columns_are_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'stages.csv';write_csv(path,[dict(stage='short',rss=None),dict(stage='long',pss=10)])
            with path.open() as f:rows=list(csv.DictReader(f))
            self.assertEqual(rows[0]['pss'],'');self.assertEqual(rows[1]['pss'],'10')
    def test_last_write_failure_and_missing_stream_are_visible(self):
        with tempfile.TemporaryDirectory() as d:
            d=Path(d);(d/'metadata.json').write_text(json.dumps(dict(return_code=0,observation_schema=1)))
            (d/'run.log').write_text('ORB profiler observation write failed\n')
            result=analyze(d)
            self.assertIn('observation_write_failed',result['issues']);self.assertIn('missing_observation_file',result['issues'])
    def test_old_run_reports_unavailable(self):
        with tempfile.TemporaryDirectory() as d:self.assertFalse(analyze(d)['available'])
    def test_damaged_csv_not_silently_accepted(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'profile_observations.csv').write_text('seq,kind\n1,x')
            self.assertTrue(analyze(d)['issues'])
    def test_early_return_and_missing_end_are_distinguished(self):
        with tempfile.TemporaryDirectory() as d:
            fields=['seq','kind','start_s','end_s','object_id','sensor_s','count','auxiliary','status','digest','thread','lost_rows','resource_valid','user_s','system_s','minor_faults','major_faults','rchar','read_bytes','syscr']
            def row(seq,status,t):
                r={k:'' for k in fields};r.update(seq=seq,kind='relocalization',start_s=1,end_s=t,object_id=4,sensor_s=1,count=0,auxiliary=0,status=status,digest=0,thread=1,lost_rows=0,resource_valid=0);return r
            p=Path(d)/'profile_observations.csv'
            with p.open('w',newline='') as f:w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows([row(1,-2,1),row(2,0,1.1)])
            r=analyze(d);self.assertEqual(r['stages']['relocalization'][0]['status'],0);self.assertFalse(r['issues']);self.assertFalse(r['background_verified'])
            with p.open('a',newline='') as f:csv.DictWriter(f,fieldnames=fields).writerow(row(3,-2,2))
            self.assertIn('unfinished_scopes',analyze(d)['issues'])
if __name__=='__main__':unittest.main()
