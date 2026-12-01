import unittest
from tools.monitor_overhead_benchmark import stability_metrics

class StabilityMetricsTests(unittest.TestCase):
    def test_steady_slope_and_tail_use_actual_timestamps(self):
        def snap(stage, at, handles, memory, added=0, removed=0):
            return {'Stage':stage,'At':at,'Handles':handles,'Private':memory*1048576,
                    'HandleTypes':{'Types':{'Event':handles-10,'Thread':8,'IoCompletion':2},'Added':{'Event':added},'Removed':{'Event':removed}}}
        row={'on':False,'measuredCycles':1000,'phases':[],
             'snaps':[snap('warm-drained',0,100,50),snap('soak-start',120,100,50),snap('soak-sample',420,105,55,5),snap('soak-sample',720,110,60,5),snap('final-idle',725,109,59,0,1)],
             'gpu':[],'starts':0,'ctsCreated':0,'ctsDisposed':0,'ctsBad':0,'drained':True,
             'hiddenFailures':0,'hiddenGpuStarts':0,'hiddenPublished':0,'timerChanges':0}
        out=stability_metrics(row)
        self.assertEqual(out['steady']['handles']['seconds'],600)
        self.assertAlmostEqual(out['steady']['private_mib']['slope_per_min'],1)
        self.assertAlmostEqual(out['tail_5min']['handles']['slope_per_min'],1)
        self.assertEqual(out['handle_changes_after_warm']['Event'],{'Added':10,'Removed':1})
        self.assertEqual(out['warm_to_idle']['handles']['net'],9)
        self.assertTrue(out['gpu_not_applicable'])
    def test_missing_steady_is_not_zero_slope(self):
        snap={'Stage':'warm-drained','At':0,'Handles':5,'Private':0,'HandleTypes':{'Types':{}}}
        row={'on':True,'measuredCycles':100,'phases':[],'snaps':[snap,dict(snap,Stage='final-idle',At=10)],
             'gpu':[],'starts':0,'ctsCreated':0,'ctsDisposed':0,'ctsBad':0,'drained':True,'hiddenFailures':0,'hiddenGpuStarts':0,'hiddenPublished':0,'timerChanges':0}
        self.assertIsNone(stability_metrics(row)['steady']['handles'])

if __name__=='__main__':unittest.main()
