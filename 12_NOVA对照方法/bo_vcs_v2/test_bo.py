import json
from pathlib import Path
import sys
import unittest
import tempfile
import time
import io
from contextlib import redirect_stdout
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bo_policy import BayesOptimizer, window_statistics
from run_bo import config, plusargs, validate_samples, parse_samples, Controller, load_inputs
from run_bo import run, write, sha, read
from audit_bo import audit
from corrected_policy import CorrectedSelector,structural_views
from nova_policy import NovaSelector,Parameters


class BayesTests(unittest.TestCase):
    def test_missing_target_coverage_cannot_win_as_novelty(self):
        h=[('hits',[1,0]),('misses',[0,0])]
        old=NovaSelector(['hits','misses'],{'g':[0,1]},h)
        new=CorrectedSelector(['hits','misses'],{'g':[0,1]},h)
        self.assertGreater(old.novelty_scores('g',[[0]])['misses'],old.novelty_scores('g',[[0]])['hits'])
        self.assertIsNone(new.novelty_scores('g',[[0]])['misses'])
        arm,d=new.choose();self.assertEqual(arm,'hits');self.assertEqual(d['eligible_test_ids'],['hits'])

    def test_structural_partition_preserves_every_bin_and_parent(self):
        names=['timer||cross||bark||name:a||0','csr||variable||data||name:b||0','timer||cross||bark||name:c||0']
        views,meta=structural_views(names,{'old':[0,1,2]})
        self.assertEqual(sorted(i for ids in views.values() for i in ids),[0,1,2])
        self.assertEqual(len(views),2);self.assertTrue(all(v['parent_cluster']=='old' for v in meta.values()))

    def test_no_gain_rotation_retains_holes(self):
        p=CorrectedSelector(['a'],{'large':[0,1,2],'other':[3,4]},[('a',[1,0,0,1,0])],stagnation_limit=2)
        for _ in range(2):
            arm,d=p.choose();self.assertEqual(d['target'],'large');p.reserve(arm);p.feedback(arm,[1,0,0,1,0],target=d['target'])
        _,d=p.choose();self.assertEqual(d['target'],'other');self.assertEqual(int(p.union.sum()),2)

    def test_no_duplicate_cold_start_while_original_inflight(self):
        p=CorrectedSelector(['a','b'],{'g':[0,1]},[('a',[1,0])]);arm,d=p.choose();self.assertEqual(arm,'b');p.reserve(arm)
        self.assertIsNone(p.choose()[0]);p.feedback('b',[1,0],target='g');self.assertIsNotNone(p.choose()[0])

    def test_parameters_depend_on_test_and_target(self):
        c=Controller(load_inputs(),'smoke');arm=c.panel[0];a,b=list(c.inputs['clusters'])[:2]
        c.records=[dict(weights=[10]*5,objective=.2,per_test={arm:dict(views={a:1.,b:0.})}),
            dict(weights=[90]*5,objective=.1,per_test={arm:dict(views={a:0.,b:1.})})]
        self.assertEqual(c.target_weights(arm,a)[0],[10]*5);self.assertEqual(c.target_weights(arm,b)[0],[90]*5)
        self.assertIsNone(c.target_weights('aon_timer_csr_rw',a)[0])
    def test_deterministic_ei_path_and_bounds(self):
        a,b=BayesOptimizer(config()),BayesOptimizer(config())
        for i in range(9):
            x,d=a.suggest();self.assertEqual((x,d),b.suggest())
            self.assertTrue(all(5<=v<=95 for v in x))
            y=-sum((v-70)**2 for v in x)/10000
            a.observe(x,y);b.observe(x,y)
        self.assertEqual(d['rule'],'gp_expected_improvement')
        self.assertEqual(a.best()[1],max(a.y))

    def test_objective_uses_window_counts(self):
        groups={'a':[0,1],'b':[2]};names=['x','y','z']
        mask=[False]*3
        self.assertAlmostEqual(window_statistics([dict(x=1,y=0,z=0)],groups,names,mask)[0],1/3)
        self.assertAlmostEqual(window_statistics([dict(x=1,y=1,z=1)],groups,names,mask)[0],1)
        self.assertEqual(window_statistics([dict(x=0,y=0,z=0)],groups,names,mask)[0],0)
        with self.assertRaises(ValueError):window_statistics([],groups,names,mask)
        with self.assertRaises(ValueError):window_statistics([dict(x=-1,y=0,z=0)],groups,names,mask)
        a=window_statistics([dict(x=1,y=0,z=0)],groups,names,[True,False,False])
        b=window_statistics([dict(x=99999,y=0,z=0)],groups,names,[True,False,False])
        self.assertEqual(a,b);self.assertEqual(a[0],0)

    def test_controller_barrier_and_budget(self):
        inputs=load_inputs();ctl=Controller(inputs,'smoke');names=inputs['names']
        for trial in range(1):
            jobs=[]
            for j in range(8):
                arm,decision=ctl.choose();self.assertEqual(decision['trial'],trial)
                self.assertEqual(arm,config()['training_panel'][j]);ctl.reserve(arm);jobs.append((trial*8+j,arm))
            self.assertEqual(ctl.choose(),(None,None))
            for rid,arm in reversed(jobs):ctl.feedback(rid,arm,[0]*4507,dict.fromkeys(names,0))
        self.assertFalse(ctl.training);self.assertEqual(ctl.total_reserved,8)
        arm,decision=ctl.choose();self.assertEqual(decision['rule'],'nova_with_target_conditioned_bo')
        self.assertEqual(len(ctl.records),1)

    def test_effective_parameter_telemetry(self):
        line='NOVA_BO_SAMPLE enabled=1 type=aon_timer_jump_vseq '+' '.join(f'p{i}=50' for i in range(5))+' '+' '.join(f'b{i}=1' for i in range(4))+' wg=2 dg=10'
        samples=parse_samples(line);validate_samples(samples,[50]*5)
        with self.assertRaises(ValueError):validate_samples(samples,[51]*5)
        samples[0]['wg']=11
        with self.assertRaises(ValueError):validate_samples(samples,[50]*5)

    def test_vendor_only_changes_allowlist(self):
        root=Path(__file__).resolve().parents[2]
        before=(root/'05_初始语料/tools/run_aon_timer_initial_corpus.py').read_text()
        after=(Path(__file__).parent/'vendor_corpus.py').read_text()
        old='if any(not arg.startswith("+aon_steer_") for arg in extra_plusargs):'
        new='if any(not re.fullmatch(r"\\+nova_bo_enable|\\+nova_bo_(escalate|regwen|sleep|aim_bite|short_gap)=(?:[5-9]|[1-8][0-9]|9[0-5])", arg) for arg in extra_plusargs):'
        expected=before.replace(old,new).replace('extra_plusargs may only contain AON Timer steering plusargs','Only bounded NOVA BO distribution plusargs are permitted')
        self.assertEqual(after,expected)

    def test_protocol_budget(self):
        c=config();self.assertEqual(c['training_candidates']['formal']*len(c['training_panel']),128)
        self.assertEqual(c['formal_budget']-128,872)
        self.assertEqual(len(plusargs([50]*5)),6)

    def test_prescaler_unused_gap_preserved(self):
        line='NOVA_BO_SAMPLE enabled=0 type=aon_timer_prescaler_vseq '+' '.join(f'p{i}=50' for i in range(5))+' '+' '.join(f'b{i}=0' for i in range(4))+' wg=2710718877 dg=3541859553'
        validate_samples(parse_samples(line),None)

    def test_reused_qualification_metadata_merges_once(self):
        from workflow_bo import qualification_rows
        result=qualification_rows({0:{'run_id':0,'qualification_kind':'low'}},[{'kind':'high'}])
        self.assertEqual(result,[{'run_id':0,'qualification_kind':'high'}])

    def test_scheduler_audit_and_tamper_detection(self):
        # These fixtures are temporary synthetic data, never VCS evidence.
        inputs=load_inputs();entries=inputs['entries'];names=inputs['names'];vector=inputs['history'][0][1].tolist()
        class Fixture:
            def __call__(self,target,rid,arm,seed,weights):
                start=time.time();entry=entries[arm]
                base=target/'batches'/f'batch_{rid//10}'/str(rid);raw=base/'raw'/entry['official_test']/'0';raw.mkdir(parents=True)
                enabled=int(weights is not None and entry['sequence'] in config()['supported_sequences'])
                line=f'NOVA_BO_SAMPLE enabled={enabled} type={entry["sequence"]} '+' '.join(f'p{i}={v}' for i,v in enumerate(weights if weights is not None else [50]*5))+' '+' '.join(f'b{i}=0' for i in range(4))+' wg=1 dg=1'
                (raw/'run.log').write_text('Time: 10 ps\n--- UVM Report Summary ---\nUVM_ERROR : 0\nUVM_FATAL : 0\nTEST PASSED CHECKS\nCPU Time: 1.25 seconds\n'+line+'\n')
                (raw/'command.txt').write_text(' '.join([str(self.simv),f'+ntb_random_seed={seed}',*plusargs(weights),*entry['run_options']]))
                counts=dict(zip(names,vector));write(base/'coverage_counts.json',counts);write(base/'bo_samples.json',parse_samples(line))
                r=dict(run_id=rid,test_id=arm,test_description=arm,test_name=entry['official_test'],official_test=entry['official_test'],
                    sequence=entry['sequence'],seed=seed,status='success',bo_weights=weights,extra_plusargs=plusargs(weights),
                    test_run_options=entry['run_options'],vcs_return_code=0,urg_return_code=0,uvm_error=0,uvm_fatal=0,uvm_pass=True,
                    parsed_bin_count=4507,run_covered_bins=sum(vector),simulator_cpu_seconds=1.25,worker_start_time=start,
                    worker_end_time=time.time(),raw_log_sha256=sha(raw/'run.log'),bo_sample_count=1,enabled_sample_count=enabled)
                write(base/'execution.json',r)
                return r,vector,counts
        with tempfile.TemporaryDirectory() as folder:
            temp=Path(folder);backend=Fixture();backend.build=temp/'build';backend.build.mkdir();backend.simv=temp/'fake_simv'
            backend.simv.write_text('SYNTHETIC TEST FIXTURE, NOT A SIMULATOR')
            write(backend.build/'build_manifest.json',dict(simv=str(backend.simv),simv_sha256=sha(backend.simv)))
            target=temp/'run'
            with redirect_stdout(io.StringIO()): summary=run(inputs,backend,target,'smoke')
            self.assertEqual((summary['completed'],summary['failed'],summary['training_completed'],summary['selection_completed']),(30,0,8,22))
            self.assertEqual(audit(target)['status'],'pass')
            rows=read(target/'training.json');rows[0]['objective']+=.1;write(target/'training.json',rows)
            with self.assertRaises(AssertionError):audit(target)

    def test_failure_stops_budget_without_retry(self):
        inputs=load_inputs();names=inputs['names']
        class FailureFixture:
            def __call__(self,target,rid,arm,seed,weights):
                time.sleep(.001 if rid==0 else .05)
                good=rid!=0
                return dict(run_id=rid,test_id=arm,seed=seed,status='success' if good else 'failed',simulator_cpu_seconds=.5),([0]*4507 if good else None),(dict.fromkeys(names,0) if good else None)
        with tempfile.TemporaryDirectory() as folder:
            temp=Path(folder);backend=FailureFixture();backend.build=temp/'build';backend.build.mkdir()
            write(backend.build/'build_manifest.json',dict(synthetic_test_fixture=True))
            with redirect_stdout(io.StringIO()): summary=run(inputs,backend,temp/'run','smoke')
            self.assertEqual((summary['submitted'],summary['completed'],summary['failed'],summary['retried']),(8,8,1,0))
            self.assertEqual(summary['status'],'stopped_for_diagnosis')
            self.assertEqual(summary['training_candidates_completed'],0)


if __name__=='__main__':unittest.main(verbosity=2)
