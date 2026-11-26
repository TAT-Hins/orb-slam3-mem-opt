import unittest
from audit_study import common_inputs, retirement_issues
from supplement_study import aggregate


class SupplementPolicy(unittest.TestCase):
    def test_shared_inputs_keep_normalized_vocabulary_and_g2o(self):
        a={'/x/normalized.txt':'v','/a/libg2o.so':'g','/a/libORB_SLAM3.so':'a'}
        b={'/x/normalized.txt':'v','/b/libg2o.so':'g','/b/libORB_SLAM3.so':'b'}
        self.assertEqual(common_inputs(a),common_inputs(b))
        b['/x/normalized.txt']='other'
        self.assertNotEqual(common_inputs(a),common_inputs(b))
        b['/x/normalized.txt']='v';b['/b/libg2o.so']='other'
        self.assertNotEqual(common_inputs(a),common_inputs(b))

    def test_archive_control_does_not_require_release(self):
        retired={'42':{'seq':'2'}}
        archived={'42':{'seq':'3','status':'1'}}
        self.assertEqual(retirement_issues('archive',retired,archived,{}),[])
        self.assertIn('retire_release_uid_mismatch',retirement_issues('reclaim',retired,archived,{}))
        self.assertIn('unexpected_release',retirement_issues('archive',retired,archived,{'42':{}}))
        archived['42']['status']='-1'
        self.assertIn('retirement_before_archive',retirement_issues('archive',retired,archived,{}))

    def test_metric_specific_quality_and_high_values_are_retained(self):
        def row(run,values,reasons):
            return dict(label='test',run=run,metrics=values,metric_reasons=reasons)
        data=[row('r1',{'ate':100.,'rss':2.},{'ate':[],'rss':[]}),
              row('r2',{'ate':200.,'rss':999.},{'ate':[],'rss':['sampling_coverage']})]
        result={r['metric']:r for r in aggregate(data)}
        self.assertEqual(result['ate']['n'],2)
        self.assertEqual(result['ate']['mean'],150.)
        self.assertEqual(result['rss']['n'],1)
        self.assertEqual(result['rss']['mean'],2.)
        self.assertEqual(result['rss']['excluded_runs'],'r2')

if __name__=='__main__':unittest.main()
