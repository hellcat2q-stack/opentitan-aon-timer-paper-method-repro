"""Separate smoke, CPU-matched Random run, independent audits and export."""
import argparse
from datetime import datetime
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

from cpu_budget_loop import patch_adapter, patch_auditor

WORK_NAME = "stage09_17test_random_cpu_match_20261203_v2"
OLD_WORK = "stage09_17test_v31_all_20261125"
FULL_NAME = "stage09_17test_v31_Full_full1000_20261125"
EXPECTED_SIMV = "8b0fd96293a6f85dc1fd3984edf1cdd68f16e6482802c85d784b3722cb0b2760"


def read(path): return json.loads(Path(path).read_text())
def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    temporary.replace(path)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inputs(root, tools):
    matrix = load(tools / "run_stage09_matrix_v30.py", "cpu_matrix_paths")
    matrix.CATALOG_PATH = "configs/aon_timer_17test_catalog.json"
    return matrix.paths(root)


def verify_frozen(work):
    for name in ("frozen_sha256.txt", "reference_frozen_manifest.txt"):
        for line in (work / name).read_text().splitlines():
            expected, path = line.split(None, 1)
            assert sha(Path(path.strip())) == expected, Path(path.strip()).name


def prepare(root, work):
    old = root / "scratch" / OLD_WORK
    full = root / "runs" / FULL_NAME
    summary, protocol = read(full / "summary.json"), read(full / "protocol.json")
    assert summary["status"] == "completed" and summary["completed"] == 1000
    assert summary["failed"] == summary["retried"] == 0
    for audit in ("audit.json", "raw_uvm_audit.json", "union_audit.json"):
        assert read(full / audit)["status"] == "pass"
    target = summary["accumulated_simulator_cpu_seconds_all_attempts"]
    assert math.isclose(target, 228945.62, abs_tol=1e-6)
    work.mkdir(exist_ok=False)
    shutil.copyfile(old / "frozen_sha256.txt", work / "reference_frozen_manifest.txt")
    shutil.copytree(old / "tools", work / "tools", ignore=shutil.ignore_patterns("__pycache__"))
    extension = work / "extension"
    extension.mkdir()
    for name in ("cpu_budget_loop.py", "workflow.py", "audit_cpu_budget.py", "test_cpu_budget.py"):
        shutil.copyfile(Path(__file__).with_name(name), extension / name)
    shutil.copyfile(Path(__file__).with_name("cpu_budget_loop.py"), work / "tools/cpu_budget_loop.py")
    shutil.copyfile(Path(__file__).with_name("audit_cpu_budget.py"), work / "tools/audit_cpu_budget.py")
    source = (old / "tools/run_stage09_v30.py").read_text()
    assert sha(old / "tools/run_stage09_v30.py") == protocol["adapter_sha256"]
    patched, changes = patch_adapter(source)
    (work / "tools/run_random_cpu_adapter.py").write_text(patched)
    audit = patch_auditor((old / "tools/audit_stage09_v30.py").read_text())
    (work / "tools/audit_random_cpu_vectors.py").write_text(audit)
    data = inputs(root, work / "tools")
    assert sha(data["simv"]) == EXPECTED_SIMV
    keys = {"initial-csv": "initial_csv_sha256", "mapping": "mapping_sha256",
            "author-source": "author_source_sha256", "baseline-source": "baseline_source_sha256",
            "conversion-source": "conversion_source_sha256", "corpus-source": "corpus_source_sha256",
            "catalog": "catalog_sha256", "simv": "simv_sha256"}
    assert all(sha(data[key]) == protocol[value] for key, value in keys.items())
    dependencies = [p for p in work.rglob("*") if p.is_file() and p.suffix in (".py", ".patch")]
    dependencies += [p for p in data.values() if p.is_file()]
    dependencies += [data["canonical-report"] / "groups.txt"]
    dependencies += [data["dv-root"] / "tools/sim.tcl", work / "reference_frozen_manifest.txt"]
    dependencies += [full / n for n in ("summary.json", "protocol.json", "coverage_curve.csv",
                                       "audit.json", "raw_uvm_audit.json", "union_audit.json")]
    dependencies += list((root / "runtime17_deps").rglob("*.py"))
    dependencies += [root / "scratch/stage08_v22_inputs_20261110/audit_stage08_urg_union_v22.py"]
    (work / "frozen_sha256.txt").write_text("".join(f"{sha(p)}  {p}\n" for p in sorted(set(dependencies))))
    write(work / "patch_audit.json", {
        "status": "pass", "source_adapter_sha256": sha(old / "tools/run_stage09_v30.py"),
        "cpu_adapter_sha256": sha(work / "tools/run_random_cpu_adapter.py"),
        "replaced_spans": changes,
        "backend_methods_unchanged": ["run_single_test", "process_completed_run", "submit_next_test"],
        "random_policy_unchanged": "uniform replacement, catalog order, seed42 separate deterministic streams",
        "original_methods_and_results_preserved": True})
    write(work / "preregistration.json", {
        "schema": "stage09-random-full-cpu-match-v1", "method": "RandomSelection",
        "created_at_server": datetime.now().astimezone().isoformat(),
        "reference_full": FULL_NAME, "reference_full_summary_sha256": sha(full / "summary.json"),
        "reference_full_protocol_sha256": sha(full / "protocol.json"),
        "cpu_budget_seconds": target, "cpu_budget_hours": target / 3600,
        "smoke_cpu_budget_seconds": 300.0,
        "count_cap": None, "workers": 10, "seed": 42,
        "initial_runs": 39, "initial_union_bins": 508, "bin_count": 4507,
        "steering": False, "retry": False, "other_methods_rerun": False,
        "fresh_run": "smoke and formal each restart from frozen39; do not reuse prior Random feedback",
        "stopping": "sum simulator CPU from completed feedback; at first sum >= target stop new submissions, drain all in-flight",
        "scoring": "longest feedback prefix with cumulative CPU <= target; no crossing/overshoot feedback credited; post-step held to target",
        "cpu_excludes": "initial39, smoke, URG/coverage parsing/selector CPU; matches original Full simulator-CPU metric",
        "failure_gate": "preserve failing attempt and drain; stop workflow without retry or changed seed",
        "acceptance": "zero failure, hash-chain/vector/reward/arm/UVM/raw-CPU audits; independent URG all-attempt and budget-prefix unions",
        "frozen_manifest_sha256": sha(work / "frozen_sha256.txt")})
    print("PREPARED", work, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--prepare", action="store_true")
    args = p.parse_args()
    root = args.root.resolve()
    work = root / "scratch" / WORK_NAME
    if args.prepare:
        prepare(root, work)
        return
    import fcntl
    lock = (work / "workflow.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    state = {"status": "running", "completed_phases": []}

    def status(**fields):
        state.update(fields, observed_at_server=datetime.now().astimezone().isoformat())
        write(work / "workflow_status.json", state)
        print(json.dumps(state), flush=True)

    env = os.environ.copy()
    env.update(PYTHONHASHSEED="0", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1",
               PYTHONPATH=os.pathsep.join([str(work / "tools"), str(root / "runtime17_deps")]),
               STAGE09_REPO_ROOT=str(root))
    data = inputs(root, work / "tools")
    env["STAGE09_AUTHOR_SOURCE"] = str(data["author-source"])
    prereg = read(work / "preregistration.json")
    try:
        status(phase="frozen_and_behavior_gates")
        verify_frozen(work)
        assert shutil.which("urg"), "URG must be on the inherited server PATH"
        subprocess.run([sys.executable, str(work / "extension/test_cpu_budget.py")], env=env, check=True)
        for phase, budget in (("smoke", prereg["smoke_cpu_budget_seconds"]),
                              ("formal", prereg["cpu_budget_seconds"])):
            run = root / "runs" / (WORK_NAME + "_" + phase)
            assert not run.exists(), "Existing run must be inspected; no implicit resume or overwrite"
            verify_frozen(work)
            status(phase=phase, run_name=run.name, cpu_budget_seconds=budget)
            cmd = [sys.executable, "-u", str(work / "tools/run_random_cpu_adapter.py"),
                   "--method", "RandomSelection", "--result-dir", str(run),
                   "--cpu-budget-seconds", str(budget), "--workers", "10", "--batch-size", "10", "--seed", "42",
                   "--reference-full-summary", str(root / "runs" / FULL_NAME / "summary.json")]
            for key, value in data.items(): cmd += ["--" + key, str(value)]
            with (work / (phase + ".log")).open("w") as log:
                subprocess.run(cmd, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, check=True)
            status(phase=phase + "_audit")
            subprocess.run([sys.executable, str(work / "tools/audit_cpu_budget.py"),
                            "--root", str(root), "--work", str(work), "--run-dir", str(run)],
                           env=env, cwd=root, check=True)
            verify_frozen(work)
            state["completed_phases"].append(phase)
        status(status="pass", phase="complete")
    except Exception as exc:
        status(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise


if __name__ == "__main__": main()
