#!/usr/bin/env python3
"""Isolated real-VCS NOVA selection + budget-counted global GP/EI training."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import random
import re
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/'tools'))
from nova_common import read, write, sha, module, source_manifest, verify_backend, REPO
from bo_policy import BayesOptimizer, window_statistics
from corrected_policy import load_inputs


def config(): return read(HERE/'config.json')


def plusargs(weights):
    if weights is None: return []
    return ['+nova_bo_enable'] + [f'+nova_bo_{p}={v}' for p, v in zip(config()['parameters'], weights)]


class Backend:
    def __init__(self, inputs, build):
        self.inputs, self.build = inputs, Path(build)
        manifest = read(self.build/'build_manifest.json')
        self.paths = verify_backend(inputs, REPO)
        if sha(Path(manifest['simv'])) != manifest['simv_sha256']:
            raise ValueError('BO simulator hash changed')
        self.paths.update(simv=Path(manifest['simv']), dv_root=Path(manifest['dv_root']))
        # Vendored worker changes only its explicit plusarg allowlist. Its command,
        # timeout, UVM, URG and CPU parsing behavior is byte-preserved otherwise.
        self.corpus = module(HERE/'vendor_corpus.py', 'nova_bo_corpus')
        self.converter = module(inputs['paths']['conversion_source'], 'nova_bo_converter')
        schema = module(inputs['paths']['stable_schema'], 'nova_bo_schema')
        self.checker = module(inputs['paths']['uvm_checker'], 'nova_bo_checker')
        self.schema = schema.StableCoverageSchema(self.converter, self.paths['canonical_report'], inputs['names'])

    def __call__(self, run, run_id, arm, seed, weights, baseline=False):
        entry = self.inputs['entries'][arm]
        base = run/'batches'/f'batch_{run_id//10}'/str(run_id)
        base.mkdir(parents=True, exist_ok=False)
        paths = verify_backend(self.inputs, REPO) if baseline else self.paths
        job = dict(result_root=str(base/'raw'), test_name=entry['official_test'], index=0, global_run_id=run_id,
            seed=seed, sequence=entry['sequence'], simv=str(paths['simv']), dv_root=str(paths['dv_root']),
            test_run_options=entry['run_options'], timeout_seconds=entry['timeout_seconds'], extra_plusargs=plusargs(weights))
        r = dict(run_id=run_id, test_id=arm, test_description=arm, test_name=entry['official_test'],
            official_test=entry['official_test'], sequence=entry['sequence'], seed=seed, bo_weights=weights,
            test_run_options=entry['run_options'], status='failed', worker_start_time=time.time(), baseline=baseline)
        counts = None
        try:
            r.update(self.corpus.run_one(job))
            raw = base/'raw'/entry['official_test']/'0'
            text = (raw/'run.log').read_text(errors='replace')
            check = self.checker.inspect_log(text, r['vcs_return_code'])
            r['strict_uvm_check'] = check
            if check['status'] != 'pass' or r['urg_return_code'] != 0: raise RuntimeError('UVM/URG check failed')
            cpu = r['simulator_cpu_seconds']
            if cpu is None or not math.isfinite(cpu) or cpu < 0: raise ValueError('Invalid simulator CPU time')
            samples = parse_samples(text)
            if not baseline:
                if not samples: raise ValueError('Missing real randomization parameter telemetry')
                validate_samples(samples, weights)
            report, _, _ = self.converter.run_urg(dict(source_root=str(base/'raw'), relative_run_dir=str(raw.relative_to(base/'raw')),
                source='online', global_run_id=run_id), base/'reports', 'urg', 300)
            counts = self.schema.parse(report, raw/'coverage/default.vdb')
            if set(counts) != set(self.inputs['names']) or any(v < 0 for v in counts.values()): raise ValueError('4507-bin schema mismatch')
            write(base/'coverage_counts.json', counts)
            write(base/'bo_samples.json', samples)
            r.update(status='success', parsed_bin_count=len(counts), run_covered_bins=sum(v > 0 for v in counts.values()),
                bo_sample_count=len(samples), enabled_sample_count=sum(s['enabled'] for s in samples), raw_log_sha256=sha(raw/'run.log'))
        except Exception as exc:
            r['error'] = f'{type(exc).__name__}: {exc}'
        r['worker_end_time'] = time.time(); r['worker_wall_seconds'] = r['worker_end_time']-r['worker_start_time']
        write(base/'execution.json', r)
        return r, ([int(counts[n]>0) for n in self.inputs['names']] if r['status']=='success' else None), counts


def parse_samples(text):
    samples = []
    for line in text.splitlines():
        if 'NOVA_BO_SAMPLE enabled=' not in line: continue
        fields = dict(re.findall(r'(enabled|type|p[0-4]|b[0-3]|wg|dg)=([^\s]+)', line))
        if len(fields) != 13: raise ValueError('Malformed BO telemetry')
        samples.append({k: (v if k=='type' else int(v)) for k, v in fields.items()})
    return samples


def validate_samples(samples, weights):
    for s in samples:
        enabled = weights is not None and s['type'] in config()['supported_sequences']
        if bool(s['enabled']) != enabled: raise ValueError('BO enable/sequence mismatch')
        expected = weights if weights is not None else [50]*5
        if [s[f'p{i}'] for i in range(5)] != expected: raise ValueError('BO plusarg not applied')
        if s['type'] != 'aon_timer_prescaler_vseq' and (not 1 <= s['wg'] <= 10 or not 1 <= s['dg'] <= 10): raise ValueError('Illegal counter gap')
        if any(s[f'b{i}'] not in (0,1) for i in range(4)): raise ValueError('Illegal Boolean sample')


class Controller:
    def __init__(self, inputs, phase):
        self.inputs, self.selector, self.c = inputs, inputs['selector'], config()
        self.model = BayesOptimizer(self.c)
        self.rounds = self.c['training_candidates'][phase]
        self.panel = self.c['training_panel']
        self.total_reserved = self.reserved = 0
        self.initial_mask=self.selector.union.copy()
        self.pending_targets={};self.last_target=None
        self.window = {}
        self.records = []
        self.model_wall_seconds = self.model_cpu_seconds = 0.0
        self.weights, self.suggestion = self._suggest()

    @property
    def training(self): return len(self.model.y) < self.rounds

    def _suggest(self):
        wall, cpu = time.perf_counter(), time.thread_time()
        result = self.model.suggest()
        self.model_wall_seconds += time.perf_counter()-wall
        self.model_cpu_seconds += time.thread_time()-cpu
        return result

    def choose(self):
        if self.training:
            if self.reserved == len(self.panel): return None, None
            return self.panel[self.reserved], dict(rule='bo_fixed_training_panel', trial=len(self.model.y),
                panel_index=self.reserved, weights=self.weights, optimizer=self.suggestion)
        arm, decision = self.selector.choose()
        self.last_target=decision['target']
        weights,record=self.target_weights(arm,self.last_target);self.weights=weights
        return arm,dict(rule='nova_with_target_conditioned_bo',selection=decision,weights=weights,parameter_choice=record)

    def target_weights(self,arm,target):
        source='aon_timer_stress_all_vseq' if arm=='aon_timer_stress_all_with_rand_reset' else arm
        if source not in self.panel:return None,dict(rule='no_supported_physical_randomization',source_test_id=None)
        best=max(range(len(self.records)),key=lambda i:(self.records[i]['per_test'][source]['views'][target],self.records[i]['objective'],-i))
        r=self.records[best]
        return list(r['weights']),dict(rule='observed_target_view_best',trial=best,source_test_id=source,
            expected_target_bins=r['per_test'][source]['views'][target],global_objective=r['objective'])

    def reserve(self, arm):
        self.pending_targets[self.total_reserved]=None if self.training else self.last_target
        self.selector.reserve(arm)
        self.total_reserved += 1
        if self.training: self.reserved += 1

    def feedback(self, run_id, arm, vector, counts):
        self.selector.feedback(arm,vector,target=self.pending_targets.pop(run_id))
        if self.training and vector is not None:
            self.window[run_id] = counts
            if len(self.window) == len(self.panel):
                ordered=[self.window[k] for k in sorted(self.window)]
                value,_=window_statistics(ordered,self.inputs['clusters'],self.inputs['names'],self.initial_mask)
                per_test={}
                for name in dict.fromkeys(self.panel):
                    rows=[ordered[i] for i,a in enumerate(self.panel) if a==name]
                    objective,views=window_statistics(rows,self.inputs['clusters'],self.inputs['names'],self.initial_mask)
                    per_test[name]=dict(objective=objective,views=views,window_runs=len(rows))
                self.records.append(dict(trial=len(self.model.y), weights=self.weights, objective=value,
                    run_ids=sorted(self.window), optimizer=self.suggestion,per_test=per_test))
                self.model.observe(self.weights, value)
                self.reserved = 0; self.window = {}
                if self.training: self.weights, self.suggestion = self._suggest()
                else: self.weights = self.model.best()[0]


def manifest(inputs):
    return {**source_manifest(inputs), **{str(p.relative_to(REPO)): sha(p) for p in HERE.rglob('*')
        if p.is_file() and p.suffix in ('.py','.json','.md') and 'evidence' not in p.relative_to(HERE).parts}}


def run(inputs, backend, target, phase):
    target.mkdir(parents=True, exist_ok=False)
    c = config(); controller = Controller(inputs, phase)
    budget = c[phase+'_budget']; rng = random.Random(c['seed'])
    seeds = [rng.randint(1,2**31-1) for _ in range(budget)]
    protocol = dict(schema='nova-bo-vcs-v1', method=c['method'], phase=phase, budget=budget, workers=c['workers'],
        seed=c['seed'], seeds=seeds, logical_batch_size=10, initial_runs=39, initial_union=508, bin_count=4507,
        cluster_count=751,selection_view_count=len(inputs['clusters']),view_metadata=inputs['view_metadata'],
        structural_views=inputs['clusters'],sequence_pool=list(inputs['entries']),test_catalog_entries=list(inputs['entries'].values()),
        bo_config=c, training_budget=controller.rounds*len(controller.panel), source_sha256=manifest(inputs),
        build_manifest=read(backend.build/'build_manifest.json'), policy=inputs['config']['policy'],
        initial_csv_sha256=inputs['config']['expected_sha256']['initial_csv'],
        conversion_source_sha256=inputs['config']['expected_sha256']['conversion_source'],
        mapping_sha256=inputs['config']['expected_sha256']['mapping'], catalog_sha256=inputs['config']['expected_sha256']['catalog'])
    write(target/'protocol.json', protocol); protocol_hash = sha(target/'protocol.json')
    chain = '0'*64; index = 0; results = []; curve = []; futures = {}
    submitted = failed = missing_cpu = max_active = 0; cpu = select_wall = select_cpu = 0.0; first = None
    def emit(kind, **fields):
        nonlocal chain, index
        e = dict(event_index=index, event=kind, timestamp=time.time(), previous_hash=chain, policy_hash=protocol_hash, **fields)
        chain = hashlib.sha256(json.dumps(e,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
        e['event_hash']=chain
        with (target/'events.jsonl').open('a') as f: f.write(json.dumps(e,allow_nan=False)+'\n')
        index += 1
        return e
    def fill(executor):
        nonlocal submitted, first, max_active, select_wall, select_cpu
        while not failed and submitted < budget and len(futures) < c['workers']:
            w, t = time.perf_counter(), time.thread_time()
            arm, decision = controller.choose()
            select_wall += time.perf_counter()-w; select_cpu += time.thread_time()-t
            if arm is None: break
            weights = list(controller.weights) if controller.weights is not None else None; stage = 'training' if controller.training else 'selection'
            controller.reserve(arm); run_id = submitted; submitted += 1
            event=emit('submit',run_id=run_id,test_id=arm,seed=seeds[run_id],decision=decision,weights=weights,
                stage=stage,feedback_count=len(results),active=len(futures)+1)
            if first is None: first=event['timestamp']
            futures[executor.submit(backend,target,run_id,arm,seeds[run_id],weights)]=(run_id,arm,stage)
            max_active=max(max_active,len(futures))
    with (target/'vectors.csv').open('w',newline='') as f:
        writer=csv.writer(f);writer.writerow(['run_id','accepted',*inputs['names']])
        with ThreadPoolExecutor(max_workers=c['workers']) as executor:
            fill(executor)
            while futures:
                done,_=wait(futures,return_when=FIRST_COMPLETED)
                for future in sorted(done,key=lambda v:futures[v][0]):
                    rid,arm,stage=futures.pop(future)
                    try: result,vector,counts=future.result()
                    except Exception as exc:
                        result=dict(run_id=rid,test_id=arm,seed=seeds[rid],status='failed',error=str(exc));vector=counts=None
                    if (result['run_id'],result['test_id'],result['seed'])!=(rid,arm,seeds[rid]):
                        result.update(status='failed',error='Worker identity mismatch');vector=counts=None
                    accepted=result['status']=='success' and vector is not None
                    before=int(controller.selector.union.sum())
                    controller.feedback(rid,arm,vector if accepted else None,counts if accepted else None)
                    failed+=int(not accepted);encoded=vector if accepted else [0]*4507
                    covered=int(controller.selector.union.sum());gain=covered-before
                    runtime=result.get('simulator_cpu_seconds')
                    if runtime is not None and math.isfinite(runtime) and runtime>=0:cpu+=runtime
                    else:missing_cpu+=1
                    result.update(feedback_order=len(results)+1,stage=stage,new_bins=gain,accumulated_covered=covered,coverage_percent=covered/4507*100)
                    results.append(result);writer.writerow([rid,accepted,*encoded]);f.flush()
                    event=emit('feedback',run_id=rid,test_id=arm,accepted=accepted,stage=stage,active=len(futures),
                        feedback_count=len(results),new_bins=gain,accumulated_covered=covered,simulator_cpu_seconds=runtime,
                        vector_sha256=hashlib.sha256(bytes(encoded)).hexdigest())
                    curve.append(dict(feedback_order=len(results),run_id=rid,accepted=accepted,stage=stage,
                        accumulated_simulator_cpu_seconds=cpu,wall_seconds=event['timestamp']-first,
                        covered_bins=covered,coverage_percent=covered/4507*100,new_bins=gain))
                    write(target/'training.json',controller.records)
                    write(target/'progress.json',dict(submitted=submitted,completed=len(results),failed=failed,active=len(futures),
                        stage='training' if controller.training else 'selection',training_candidates_completed=len(controller.records),
                        coverage_bins=covered,denominator=4507,event_head=chain))
                    print(f'NOVA_BO_PROGRESS {len(results)}/{budget} failed={failed} covered={covered}/4507 stage={stage}',flush=True)
                fill(executor)
    emit('finished',submitted=submitted,completed=len(results),failed=failed)
    summary=dict(method=c['method'],status='stopped_for_diagnosis' if failed else 'completed' if len(results)==budget else 'coverage_closed',
        submitted=submitted,completed=len(results),failed=failed,retried=0,accepted=len(results)-failed,max_active_workers=max_active,
        bin_count=4507,initial_union_bins=508,final_covered_bins=int(controller.selector.union.sum()),
        final_coverage_percent=float(controller.selector.union.mean()*100),accumulated_simulator_cpu_seconds_all_attempts=cpu,
        training_simulator_cpu_seconds=sum(r.get('simulator_cpu_seconds') or 0 for r in results if r['stage']=='training'),
        selection_simulator_cpu_seconds=sum(r.get('simulator_cpu_seconds') or 0 for r in results if r['stage']=='selection'),
        training_completed=sum(r['stage']=='training' for r in results),selection_completed=sum(r['stage']=='selection' for r in results),
        model_cpu_seconds=controller.model_cpu_seconds,model_wall_seconds=controller.model_wall_seconds,
        total_simulator_plus_policy_cpu_seconds=cpu+controller.model_cpu_seconds+select_cpu,
        selector_cpu_seconds=select_cpu,selector_wall_seconds=select_wall,missing_cpu_time_count=missing_cpu,
        wall_seconds=curve[-1]['wall_seconds'] if curve else 0,policy_sha256=protocol_hash,event_chain_head=chain,
        global_best_weights=controller.model.best()[0] if controller.records else None,
        parameter_selection='per-test/per-target-view observed candidates; unsupported tests disabled',
        training_candidates_completed=len(controller.records))
    write(target/'summary.json',summary);write(target/'run_results.json',results)
    with (target/'coverage_curve.csv').open('w',newline='') as f:
        if curve:
            writer=csv.DictWriter(f,fieldnames=list(curve[0]));writer.writeheader();writer.writerows(curve)
    return summary


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--build',type=Path,required=True);p.add_argument('--run-dir',type=Path,required=True)
    p.add_argument('--phase',choices=['smoke','formal'],required=True);a=p.parse_args()
    inputs=load_inputs();s=run(inputs,Backend(inputs,a.build),a.run_dir,a.phase)
    sys.exit(0 if s['status']=='completed' and not s['failed'] else 1)
