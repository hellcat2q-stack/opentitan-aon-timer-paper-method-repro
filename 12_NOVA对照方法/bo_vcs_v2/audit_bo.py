#!/usr/bin/env python3
"""Replay BO and NOVA decisions and verify each real log/count/vector/cost."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import random
import numpy as np
from run_bo import Controller, config, plusargs, parse_samples, validate_samples, load_inputs, read, write, sha, module
from nova_common import verify_sources


def audit(run):
    inputs=load_inputs();p=read(run/'protocol.json');s=read(run/'summary.json');c=config()
    verify_sources(p['source_sha256'])
    assert p['bo_config']==c and p['method']==s['method']==c['method']
    assert p['budget']==c[p['phase']+'_budget'] and p['workers']==c['workers']==10
    assert p['initial_runs']==39 and p['initial_union']==508 and p['bin_count']==4507 and p['cluster_count']==751
    assert p['selection_view_count']==len(inputs['clusters']) and p['structural_views']==inputs['clusters']
    assert p['view_metadata']==inputs['view_metadata']
    assert p['test_catalog_entries']==list(inputs['entries'].values()) and p['sequence_pool']==list(inputs['entries'])
    for key in ('initial_csv','mapping','catalog','conversion_source'):
        assert p[key+'_sha256']==inputs['config']['expected_sha256'][key]
    assert p['policy']==inputs['config']['policy']
    assert sha(Path(p['build_manifest']['simv']))==p['build_manifest']['simv_sha256']
    rng=random.Random(c['seed']);assert p['seeds']==[rng.randint(1,2**31-1) for _ in range(p['budget'])]
    assert s['policy_sha256']==sha(run/'protocol.json')
    controller=Controller(inputs,p['phase'])
    checker=module(inputs['paths']['uvm_checker'],'nova_bo_audit_checker')
    with (run/'vectors.csv').open(newline='') as f:
        reader=csv.reader(f);assert next(reader)==['run_id','accepted',*inputs['names']];rows=list(reader)
    results=read(run/'run_results.json')
    with (run/'coverage_curve.csv').open(newline='') as f: curves=list(csv.DictReader(f))
    assert len(rows)==len(results)==len(curves)==s['completed']
    previous='0'*64;submits={};feedback={};active=max_active=0;first=None;cpu=training_cpu=0.;logs=[];last=None
    for index,line in enumerate((run/'events.jsonl').read_text().splitlines()):
        e=json.loads(line);claimed=e.pop('event_hash')
        assert e['event_index']==index and e['previous_hash']==previous and e['policy_hash']==s['policy_sha256']
        previous=hashlib.sha256(json.dumps(e,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
        assert previous==claimed
        if e['event']=='submit':
            rid=e['run_id'];assert rid==len(submits) and rid<p['budget']
            assert e['feedback_count']==len(feedback) and active<c['workers'] and e['seed']==p['seeds'][rid]
            arm,decision=controller.choose();assert (arm,decision)==(e['test_id'],e['decision']),f'Decision mismatch at {rid}'
            assert e['weights']==controller.weights
            assert e['stage']==('training' if controller.training else 'selection')
            if e['stage']=='selection' and active==c['workers']-1: assert last in ('submit','feedback')
            controller.reserve(arm);active+=1;max_active=max(max_active,active);assert e['active']==active
            submits[rid]=e;first=e['timestamp'] if first is None else first
        elif e['event']=='feedback':
            rid=e['run_id'];order=len(feedback);assert rid in submits and rid not in feedback
            r=results[order];row=rows[order];curve=curves[order];arm=submits[rid]['test_id'];entry=inputs['entries'][arm]
            assert row[:2]==[str(rid),'True'] and e['accepted'] and r['status']=='success'
            vector=np.asarray(row[2:],dtype=np.uint8);assert len(vector)==4507 and np.isin(vector,(0,1)).all()
            assert e['vector_sha256']==hashlib.sha256(bytes(vector)).hexdigest()
            assert r['run_id']==rid and r['test_id']==r['test_description']==e['test_id']==arm
            assert r['seed']==p['seeds'][rid] and r['test_run_options']==entry['run_options']
            assert r['sequence']==entry['sequence'] and r['test_name']==entry['official_test']
            assert r['extra_plusargs']==plusargs(submits[rid]['weights']) and r['bo_weights']==submits[rid]['weights']
            base=run/'batches'/f'batch_{rid//10}'/str(rid);raw=base/'raw'/entry['official_test']/'0'
            execution=read(base/'execution.json')
            assert all(execution[k]==r[k] for k in ('run_id','test_id','seed','status','bo_weights','extra_plusargs','worker_start_time','worker_end_time'))
            assert submits[rid]['timestamp']<=r['worker_start_time']<=r['worker_end_time']<=e['timestamp']
            text=(raw/'run.log').read_text(errors='replace');check=checker.inspect_log(text,r['vcs_return_code'])
            assert check['status']=='pass' and r['urg_return_code']==0 and r['uvm_error']==r['uvm_fatal']==0
            assert r['uvm_pass'] and r['raw_log_sha256']==sha(raw/'run.log')
            samples=parse_samples(text);validate_samples(samples,r['bo_weights']);assert samples==read(base/'bo_samples.json')
            assert r['bo_sample_count']==len(samples) and r['enabled_sample_count']==sum(t['enabled'] for t in samples)
            counts=read(base/'coverage_counts.json');assert set(counts)==set(inputs['names'])
            assert vector.tolist()==[int(counts[n]>0) for n in inputs['names']]
            assert int(vector.sum())==r['run_covered_bins'] and r['parsed_bin_count']==4507
            command=(raw/'command.txt').read_text()
            assert str(p['build_manifest']['simv']) in command and f'+ntb_random_seed={r["seed"]}' in command
            assert all(arg in command.split() for arg in r['extra_plusargs']+entry['run_options'])
            before=int(controller.selector.union.sum());controller.feedback(rid,arm,vector,counts)
            covered=int(controller.selector.union.sum());gain=covered-before
            assert e['new_bins']==r['new_bins']==gain and e['accumulated_covered']==r['accumulated_covered']==covered
            assert e['stage']==r['stage']==submits[rid]['stage']
            runtime=r['simulator_cpu_seconds'];assert math.isfinite(runtime) and runtime>=0 and runtime==e['simulator_cpu_seconds']
            cpu+=runtime
            if r['stage']=='training':training_cpu+=runtime
            expected=dict(feedback_order=order+1,run_id=rid,accumulated_simulator_cpu_seconds=cpu,
                wall_seconds=e['timestamp']-first,covered_bins=covered,coverage_percent=covered/4507*100,new_bins=gain)
            for k,v in expected.items():assert math.isclose(float(curve[k]),v,abs_tol=1e-7),(rid,k)
            assert curve['accepted']=='True' and curve['stage']==r['stage']
            active-=1;assert e['active']==active and e['feedback_count']==r['feedback_order']==order+1
            feedback[rid]=e;logs.append(dict(run_id=rid,log_sha256=sha(raw/'run.log'),**check))
        elif e['event']=='finished':
            assert e['submitted']==len(submits) and e['completed']==len(feedback) and e['failed']==0
        else:raise ValueError('Unknown event')
        last=e['event']
    assert last=='finished' and active==0 and previous==s['event_chain_head']
    assert s['submitted']==s['completed']==s['accepted']==len(feedback)==p['budget'] and s['failed']==s['retried']==0
    assert s['status']=='completed' and s['missing_cpu_time_count']==0 and s['max_active_workers']==max_active
    assert controller.records==read(run/'training.json')
    assert s['training_completed']==p['training_budget']==controller.rounds*len(controller.panel)
    assert s['selection_completed']==p['budget']-p['training_budget']
    assert s['training_candidates_completed']==controller.rounds and s['global_best_weights']==controller.model.best()[0]
    for actual,expected in [(s['accumulated_simulator_cpu_seconds_all_attempts'],cpu),
        (s['training_simulator_cpu_seconds'],training_cpu),(s['selection_simulator_cpu_seconds'],cpu-training_cpu),
        (s['wall_seconds'],float(curves[-1]['wall_seconds'])),(s['final_coverage_percent'],covered/4507*100)]:
        assert math.isclose(actual,expected,abs_tol=1e-6)
    assert s['final_covered_bins']==covered
    assert math.isclose(s['total_simulator_plus_policy_cpu_seconds'],
        cpu+s['model_cpu_seconds']+s['selector_cpu_seconds'],abs_tol=1e-6)
    write(run/'raw_uvm_audit.json',dict(status='pass',checked_runs=len(logs),cases=logs,raw_logs_exported=False))
    result=dict(status='pass',method=c['method'],budget=p['budget'],completed=len(feedback),failed=0,retried=0,
        final_covered_bins=covered,bin_count=4507,bo_and_nova_decisions_replayed=True,fixed_window_objectives_recomputed=True,
        training_counts_in_total_budget=True,all_raw_counts_vectors_uvm_seeds_plusargs_verified=True,
        protocol_sha256=sha(run/'protocol.json'),event_chain_head=previous)
    write(run/'audit.json',result);return result


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--run-dir',type=Path,required=True)
    print(json.dumps(audit(p.parse_args().run_dir)),flush=True)
