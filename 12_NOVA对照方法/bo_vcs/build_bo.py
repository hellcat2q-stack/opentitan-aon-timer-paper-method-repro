#!/usr/bin/env python3
"""Copy repaired V31 source/build, add opt-in distributions, rebuild in isolation."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import time


PARAMETERS = ['escalate', 'regwen', 'sleep', 'aim_bite', 'short_gap']
FIELDS = ['initial_lc_escalate_en', 'wdog_regwen', 'initial_sleep_mode', 'aim_bite']


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def patch_base(text):
    declarations = '\n  // NOVABayesDistVCS: opt-in legal-domain distribution weights.\n  bit nova_bo_enabled;\n  bit nova_bo_gap_enabled;\n'
    declarations += ''.join(f'  int unsigned nova_bo_{p} = 50;\n' for p in PARAMETERS)
    constraints = '\n  constraint nova_bo_distribution_c {\n    if (nova_bo_enabled) {\n'
    for p, field in zip(PARAMETERS, FIELDS):
        constraints += f'      {field} dist {{1 := nova_bo_{p}, 0 := (100 - nova_bo_{p})}};\n'
    constraints += '      if (nova_bo_gap_enabled) {\n'
    for field in ['wkup_count_gap', 'wdog_count_gap']:
        constraints += f'      {field} dist {{[1:3] :/ nova_bo_short_gap, [4:10] :/ (100 - nova_bo_short_gap)}};\n'
    constraints += '      }\n'
    constraints += '    }\n  }\n'
    parse = '\n    nova_bo_enabled = $test$plusargs("nova_bo_enable");\n'
    parse += '    if (!(get_type_name() inside {"aon_timer_smoke_vseq", "aon_timer_prescaler_vseq", "aon_timer_jump_vseq", "aon_timer_stress_all_vseq"})) nova_bo_enabled = 0;\n'
    parse += '    nova_bo_distribution_c.constraint_mode(nova_bo_enabled);\n'
    parse += '    nova_bo_gap_enabled = nova_bo_enabled && (get_type_name() != "aon_timer_prescaler_vseq");\n'
    for p in PARAMETERS:
        parse += f'    nova_bo_{p} = 50;\n    if ($value$plusargs("nova_bo_{p}=%d", parsed_field)) nova_bo_{p} = parsed_field;\n'
        parse += f'    if (nova_bo_{p} < 5 || nova_bo_{p} > 95) `uvm_fatal("NOVA_BO", "Invalid {p} weight")\n'
    # All fields remain non-random configuration; no extra randomize calls.
    fmt = 'NOVA_BO_SAMPLE enabled=%0d type=%s ' + ' '.join(f'p{i}=%0d' for i in range(5)) + ' ' + ' '.join(f'b{i}=%0d' for i in range(4)) + ' wg=%0d dg=%0d'
    args = ['nova_bo_enabled', 'get_type_name()'] + ['nova_bo_'+p for p in PARAMETERS] + FIELDS + ['wkup_count_gap', 'wdog_count_gap']
    log = '\n    `uvm_info("NOVA_BO", $sformatf("'+fmt+'", '+', '.join(args)+'), UVM_LOW)\n'
    anchors = [('  bit full_threshold_domain;', declarations+'\n  bit full_threshold_domain;'),
               ('  constraint thold_count_c {', constraints+'\n  constraint thold_count_c {'),
               ('    super.pre_randomize();', '    super.pre_randomize();'+parse),
               ('    super.post_randomize();', '    super.post_randomize();'+log)]
    for old, new in anchors:
        if text.count(old) != 1:
            raise ValueError('V31 patch anchor mismatch: '+old)
        text = text.replace(old, new)
    return text


def main():
    p = argparse.ArgumentParser(); p.add_argument('--root', type=Path, required=True); p.add_argument('--work', type=Path, required=True)
    a = p.parse_args(); root, work = a.root.resolve(), a.work.resolve()
    baseline = root/'scratch/stage09_17test_repair_v2_20261125'
    work.mkdir(parents=True, exist_ok=False)
    start = time.time()
    for name in ['source', 'build_scratch']:
        subprocess.run(['cp', '-a', '--reflink=auto', str(baseline/name), str(work/name)], check=True)
    source = work/'source/opentitan'
    rel = Path('hw/ip/aon_timer/dv/env/seq_lib/aon_timer_base_vseq.sv')
    original = (baseline/'source/opentitan'/rel).read_text()
    (source/rel).write_text(patch_base(original))
    generated = list((work/'build_scratch').rglob('aon_timer_base_vseq.sv'))
    def tokens(s): return re.sub(r'\s+', '', re.sub(r'//[^\n]*', '', s))
    if len(generated) != 1 or tokens(generated[0].read_text()) != tokens(original):
        raise ValueError('Generated V31 compile source does not match repaired source')
    generated_before_sha256 = sha(generated[0])
    generated[0].write_text(patch_base(generated[0].read_text()))
    # Rewrite copied generated build metadata, including legacy absolute source paths.
    replacements = [(str(baseline), str(work)),
        (str(root.parent/'opentitan_aon_timer_paper_method_repro/scratch/stage08_v30_wkup_phase_bound_20261111/source/opentitan'), str(source))]
    changed = []
    for f in (work/'build_scratch').rglob('*'):
        if f.is_file() and f.suffix in ('.scr','.f','.cfg','.h','.svh','.sh','.mk','.json','.yml'):
            try: content = f.read_text()
            except (UnicodeError, OSError): continue
            replacement = content
            for before, after in replacements: replacement = replacement.replace(before, after)
            if content != replacement: f.write_text(replacement); changed.append(str(f.relative_to(work)))
    command = (baseline/'vcs_rebuild.sh').read_text()
    for before, after in replacements: command = command.replace(before, after)
    (work/'vcs_rebuild.sh').write_text(command)
    protected = {}
    for base in ['hw/ip/aon_timer/rtl', 'hw/ip/aon_timer/dv']:
        for before in (baseline/'source/opentitan'/base).rglob('*'):
            if before.is_file():
                r = before.relative_to(baseline/'source/opentitan')
                if r == rel: continue
                if sha(before) != sha(source/r): raise ValueError('Protected source changed: '+str(r))
                protected[str(r)] = sha(before)
    simv = work/'build_scratch/stage08-ucb-v30/aon_timer-sim-vcs/default/simv'
    # Ensure a copied old binary cannot be mistaken for a successful new build.
    simv.unlink()
    with (work/'build.log').open('w') as log:
        result = subprocess.run(['bash', str(work/'vcs_rebuild.sh')], stdout=log, stderr=subprocess.STDOUT)
    if result.returncode or not simv.exists(): raise RuntimeError('Independent BO compilation failed; see build.log')
    manifest = dict(status='pass', simv_sha256=sha(simv), baseline_simv_sha256=sha(baseline/simv.relative_to(work)),
        base_before_sha256=hashlib.sha256(original.encode()).hexdigest(), base_after_sha256=sha(source/rel),
        generated_base_before_sha256=generated_before_sha256, generated_base_after_sha256=sha(generated[0]),
        protected_source_sha256=protected, changed_build_metadata=changed, build_wall_seconds=time.time()-start,
        source=str(source), simv=str(simv), dv_root=str(source/'hw/dv'))
    (work/'build_manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
    print(json.dumps({k:v for k,v in manifest.items() if k not in ('protected_source_sha256','changed_build_metadata')}), flush=True)


if __name__ == '__main__': main()
