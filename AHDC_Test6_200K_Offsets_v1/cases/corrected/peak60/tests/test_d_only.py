"""D-only release tests. The database values in this module are synthetic."""
import csv, hashlib, importlib.util, json, sys, tempfile, unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
def mod(k,p):
    s=importlib.util.spec_from_file_location(k,p)
    m=importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m
run=mod('test_d_runner',ROOT/'run.py')
wf=ROOT/run.WORKFLOW_REL
ts=mod('check_d_t0',wf/'T0Support.py')
ctr=mod('check_d_workflow',wf/'controller.py')

class TestOrdinary(unittest.TestCase):
    def test_identity_and_selection(self):
        cfg=run.load_configuration()
        run.verify_package()
        self.assertEqual(cfg['residual_mode'],'ordinary')
        self.assertEqual(Path(cfg['work_directory']).name,run.VERSION+'_work')
        self.assertEqual(cfg['results_zip'],run.VERSION+'_Results.zip')
        self.assertEqual(ctr.RESIDUAL_FIELD,'AHDC::hits.residual')
        self.assertEqual(ctr.FIT_DISTANCE,'doca - residual')
        self.assertEqual(ctr.SELECTION_DISTANCE,ctr.FIT_DISTANCE)
        self.assertEqual(ctr.SOURCE_RECORDS,200000)
        self.assertEqual(ctr.ITERATIONS,5)
        self.assertEqual(tuple(ctr.MODELS),('GAUSSIAN_PSF','GAUSSIAN_DIRECT','CAUCHY'))
        self.assertEqual({x.name for x in wf.parent.iterdir() if x.is_dir()},{'ordinary'})
        self.assertEqual(set(run.helpers().native_cli.MODE_INFO),{'ordinary'})
        self.assertEqual(ctr.study_context()['t0_input_sha256'],run.T0_SHA)
        self.assertEqual(run.sha(wf/'FitStage.groovy'),run.read_json(ROOT/'reference/Build_Inputs.json')['pack_fitter_sha256'])
        for name in ('Count.groovy','counts.py','DistanceAudit.py'):
            self.assertEqual(run.sha(wf/name),run.read_json(ROOT/'reference/Build_Inputs.json')['unchanged_ordinary_sources'][name])
        with self.assertRaises(ValueError):
            run.helpers().validate_study(dict(ctr.STUDY,residual_mode='left-right'))
    def test_bundled_offset_merge(self):
        b=ts.load_bundle(wf,22522)
        rows=ts.parse_text((ROOT/run.load_configuration()['t0_file']).read_text())
        uploaded={ts.key(r):r['t0'] for r in rows}
        keys=sorted((1,l,w) for l,n in [(11,47),(21,56),(22,56),(31,72),(32,72),(41,87),(42,87),(51,99)] for w in range(1,n+1))
        def gen(offset):
            return [dict(zip(ts.COLS,map(str,(*kk,offset+j/100,1,2,3,4)))) for j,kk in enumerate(keys)]
        ref,default=gen(100),gen(300)
        table,info=ts.merge_t0(ref[::-1],b['rows'][::-1],default[::-1],b['config'],set(keys))
        self.assertEqual(len(uploaded),571)
        self.assertEqual(info['missing_keys'],run.MISSING)
        self.assertEqual(len(table),576)
        for j,row in enumerate(table):
            self.assertEqual(ts.key(row),keys[j])
            self.assertEqual(row['t0'],uploaded.get(keys[j],default[j]['t0']))
            self.assertEqual({**row,'t0':ref[j]['t0']},ref[j])
    def test_reject_centroid_uncertainty(self):
        with tempfile.TemporaryDirectory() as td:
            dest=Path(td)
            for model in ctr.MODELS:
                (dest/'FIT_COMPLETE.json').write_text('{"usable_slices_for_t2d":1}')
                (dest/'Slices.csv').write_text('model,group,bin,time_ns,native_valid,usable_for_t2d,center_mm,width_signed_mm,width_abs_mm,t2d_error_mm\n'+model+',SL1_L1,0,2.5,true,true,0.35,0.21,0.21,0.21\n')
                head='model,group,bin,time_ns,center_mm,t2d_error_mm\n'
                point=model+',SL1_L1,0,2.5,0.35,0.21\n'
                (dest/'T2D_Points.csv').write_text(head+point)
                ctr.verify_slice_points(dest,model)
                original = (dest/'Slices.csv').read_text()
                for invalid in ('false','NO_NATIVE_FIT_FUNCTION',''):
                    (dest/'Slices.csv').write_text(original.replace(',true,true,',','+invalid+',true,'))
                    with self.assertRaises(RuntimeError): ctr.verify_slice_points(dest,model)
                (dest/'Slices.csv').write_text(original)
                for corrupt in [head+point.replace(',0.21',',0.003'),head,head+point+point]:
                    (dest/'T2D_Points.csv').write_text(corrupt)
                    with self.assertRaises(RuntimeError): ctr.verify_slice_points(dest,model)
