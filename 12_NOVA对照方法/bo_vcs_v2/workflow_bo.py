#!/usr/bin/env python3
"""Reuse unchanged physical-build qualification, smoke30/audit/URG, then formal1000."""
from datetime import datetime
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from run_bo import HERE,REPO,Backend,load_inputs,read,write,sha,manifest,parse_samples,validate_samples,plusargs
from nova_common import verify_sources


def qualification_rows(results,jobs):
    return [{**results[k],'qualification_kind':jobs[k]['kind']} for k in sorted(results)]


def verify_physical_qualification(inputs,backend):
    prior=REPO/'scratch/nova_bo_17test_20261129_v4'
    report=read(prior/'qualification/qualification.json')
    assert report['status']=='pass' and report['simulation_runs']==97 and report['failed']==0
    assert report['build_manifest_sha256']==sha(backend.build/'build_manifest.json')
    protocol=read(prior/'formal1000/protocol.json')
    assert protocol['build_manifest']==read(backend.build/'build_manifest.json')
    assert protocol['initial_csv_sha256']==inputs['config']['expected_sha256']['initial_csv']
    for relative,expected in protocol['source_sha256'].items():
        if '/bo_vcs/' in relative or relative in [str(p.relative_to(REPO)) for p in inputs['paths'].values() if p!=inputs['paths']['config']]:
            assert sha(REPO/relative)==expected,relative
    for relative,expected in protocol['build_manifest']['protected_source_sha256'].items():
        assert sha(Path(protocol['build_manifest']['source'])/relative)==expected
    checked=0
    for rid in range(97):
        base=prior/'qualification/batches'/f'batch_{rid//10}'/str(rid)
        r=read(base/'execution.json');entry=inputs['entries'][r['test_id']]
        assert r['status']=='success' and r['test_run_options']==entry['run_options']
        raw=base/'raw'/entry['official_test']/'0';text=(raw/'run.log').read_text(errors='replace')
        assert backend.checker.inspect_log(text,r['vcs_return_code'])['status']=='pass' and r['urg_return_code']==0
        assert r['raw_log_sha256']==sha(raw/'run.log') and r['simulator_cpu_seconds']==backend.corpus.parse_cpu_seconds(text)
        assert r['extra_plusargs']==plusargs(r['bo_weights'])
        if not r['baseline']:
            samples=parse_samples(text);validate_samples(samples,r['bo_weights'])
            assert samples==read(base/'bo_samples.json')
        assert set(read(base/'coverage_counts.json'))==set(inputs['names'])
        checked+=1
    return dict(status='pass',kind='revalidated_existing_physical_build_qualification',new_simulations=0,checked_original_runs=checked,
        source_report_sha256=sha(prior/'qualification/qualification.json'),source_report=str(prior/'qualification/qualification.json'),
        simv_sha256=protocol['build_manifest']['simv_sha256'],original_qualification_cpu_seconds=report['simulator_cpu_seconds'],
        original_qualification_wall_seconds=report['wall_seconds'],note='Same simv/RTL/scoreboard/coverage model and plusarg ABI. New policy is exercised by independent smoke30; old test outcomes are not inserted into its learning history.')


def export(run,destination):
    destination.mkdir(parents=True,exist_ok=False)
    for name in ['protocol.json','summary.json','audit.json','raw_uvm_audit.json','union_audit.json','coverage_curve.csv',
                 'training.json','events.jsonl','vectors.csv']:
        text=(run/name).read_text().replace(str(REPO),'<ROOT>').replace(str(REPO.parent),'<SERVER_HOME>')
        (destination/name).write_text(text)
    safe={'run_id','test_id','test_description','test_name','official_test','sequence','seed','test_run_options','extra_plusargs',
        'bo_weights','status','vcs_return_code','urg_return_code','uvm_pass','uvm_error','uvm_fatal','parsed_bin_count','run_covered_bins',
        'simulator_cpu_seconds','stage','feedback_order','new_bins','accumulated_covered','coverage_percent','bo_sample_count',
        'enabled_sample_count','raw_log_sha256','worker_start_time','worker_end_time','worker_wall_seconds'}
    write(destination/'run_results.json',[{k:v for k,v in r.items() if k in safe} for r in read(run/'run_results.json')])
    (destination/'sha256.txt').write_text(''.join(f'{sha(p)}  {p.name}\n' for p in sorted(destination.iterdir()) if p.name!='sha256.txt'))


def main():
    p=argparse.ArgumentParser();p.add_argument('--build',type=Path,required=True);p.add_argument('--work',type=Path,required=True)
    a=p.parse_args();a.work.mkdir(parents=True,exist_ok=False)
    inputs=load_inputs();frozen=manifest(inputs);write(a.work/'frozen_sources.json',frozen)
    env=os.environ.copy();env.update(PYTHONHASHSEED='0',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1')
    state=dict(status='running',phase='tests',completed=[])
    def status(**fields):
        state.update(fields,observed_at_server=datetime.now().astimezone().isoformat());write(a.work/'status.json',state)
        print(json.dumps(state),flush=True)
    def call(command,log):
        with (a.work/log).open('w') as f:
            subprocess.run(command,cwd=REPO,env=env,stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,check=True)
    try:
        status();call([sys.executable,str(HERE/'test_bo.py')],'unit_tests.log')
        backend=Backend(inputs,a.build);status(phase='physical_qualification_revalidation')
        qual=verify_physical_qualification(inputs,backend);write(a.work/'qualification.json',qual)
        state['completed'].append('physical_qualification_revalidated')
        evidence=a.work/'evidence';evidence.mkdir()
        for phase in ['smoke','formal']:
            verify_sources(frozen);run=a.work/('smoke30' if phase=='smoke' else 'formal1000')
            status(phase=phase,run_name=run.name)
            call([sys.executable,'-u',str(HERE/'run_bo.py'),'--build',str(a.build),'--run-dir',str(run),'--phase',phase],phase+'.log')
            verify_sources(frozen);status(phase=phase+'_audit')
            call([sys.executable,str(HERE/'audit_bo.py'),'--run-dir',str(run)],phase+'_audit.log')
            if phase=='smoke':
                events=[json.loads(t) for t in (run/'events.jsonl').read_text().splitlines()]
                scored=sum(e['event']=='submit' and e.get('stage')=='selection' and
                    e['decision']['selection']['rule']=='nova_positive_evidence_ensemble_nn' for e in events)
                if not scored:raise RuntimeError('smoke did not exercise corrected scoring; preserve and diagnose before formal')
                write(run/'corrected_scoring_gate.json',dict(status='pass',real_scored_submissions=scored))
            call([sys.executable,str(REPO/'08_两层UCB在线复现/tools/audit_stage08_urg_union_v22.py'),
                '--root',str(REPO),'--run-dir',str(run),'--output-dir',str(a.work/(phase+'_urg_union'))],phase+'_urg.log')
            union=a.work/(phase+'_urg_union')/'union_audit.json'
            if read(union)['status']!='pass':raise RuntimeError('Independent URG union audit failed')
            shutil.copyfile(union,run/'union_audit.json');export(run,evidence/phase)
            state['completed'].append(phase)
        status(status='pass',phase='complete')
    except Exception as exc:
        status(status='failed',phase='stopped_for_diagnosis',error=f'{type(exc).__name__}: {exc}');raise


if __name__=='__main__':main()
