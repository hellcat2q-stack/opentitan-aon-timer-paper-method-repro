"""Audit actual CPU, deterministic schedule, strict prefix and two URG unions."""
import argparse
import csv
from decimal import Decimal
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys


def read(path): return json.loads(Path(path).read_text())
def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--run-dir", type=Path, required=True)
    args = p.parse_args()
    root, work, run = args.root, args.work, args.run_dir
    tools = work / "tools"
    sys.path.insert(0, str(tools))
    from verify_stage08_uvm_replay import inspect_log
    from export_stage09_v30 import export_run, manifest
    initial = root / "runs/stage08_inputs_xml_20261110_v20_retry1/coverage_bin_by_run.csv"
    mapping = root / "runs/stage07_recluster_xml_20261110_v20/bin_to_cluster.csv"
    subprocess.run([sys.executable, str(tools / "audit_random_cpu_vectors.py"), "--run-dir", str(run),
                    "--initial-csv", str(initial), "--mapping", str(mapping)], check=True)
    protocol, summary = read(run / "protocol.json"), read(run / "summary.json")
    assert summary["status"] == "completed" and summary["failed"] == summary["retried"] == 0
    full = root / "runs/stage09_17test_v31_Full_full1000_20261125"
    reference = read(full / "protocol.json")
    fields = ("initial_csv_sha256", "mapping_sha256", "author_source_sha256", "baseline_source_sha256",
              "conversion_source_sha256", "corpus_source_sha256", "simv_sha256", "catalog_sha256",
              "canonical_report_sha256", "workers", "seed", "logical_batch_size", "initial_runs",
              "initial_union", "bin_count", "sequence_pool", "test_catalog_entries")
    matches = {key: protocol[key] == reference[key] for key in fields}
    assert all(matches.values()), matches
    assert protocol["reference_full_summary_sha256"] == sha(full / "summary.json")
    write(run / "input_comparison.json", {"status": "pass", "matching_fields": matches,
          "scope": "Same frozen Full inputs/backend; only Random selection and CPU stop differ"})
    results = read(run / "run_results.json")
    raw_cases, cpu_by_run = [], {}
    catalog = {e["id"]: e for e in protocol["test_catalog_entries"]}
    for result in results:
        i = result["run_id"]
        directory = run / "batches" / f"batch_{i // protocol['logical_batch_size']}" / str(i)
        raw = directory / "raw" / result["test_name"] / "0"
        log = (raw / "run.log").read_text(errors="replace")
        checked = inspect_log(log, result["vcs_return_code"])
        assert checked["status"] == "pass", (i, checked)
        cpu_match = re.search(r"^CPU Time:\s*([0-9.]+)\s+seconds", log, re.M)
        assert cpu_match, i
        cpu = Decimal(cpu_match.group(1))
        assert cpu.is_finite() and cpu > 0 and float(cpu) == result["simulator_cpu_seconds"]
        cpu_by_run[i] = cpu
        assert result["urg_return_code"] == result["vcs_return_code"] == 0
        entry = catalog[result["test_id"]]
        command = (raw / "command.txt").read_text()
        assert "+UVM_TEST_SEQ=" + entry["sequence"] in command
        assert all(opt in command for opt in entry["run_options"])
        assert "+aon_steer_" not in command
        raw_cases.append({"run_id": i, "status": "pass", "simulator_cpu_seconds": float(cpu),
                          "strict_uvm_check": checked, "run_log_sha256": sha(raw / "run.log"),
                          "command_sha256": sha(raw / "command.txt"),
                          "execution_sha256": sha(directory / "execution.json"),
                          "coverage_counts_sha256": sha(directory / "coverage_counts.json")})
    write(run / "raw_uvm_audit.json", {"status": "pass", "checked_runs": len(raw_cases),
          "cpu_independently_reread_from_vcs_logs": True, "raw_logs_exported": False, "cases": raw_cases})
    target = Decimal(str(protocol["cpu_budget_seconds"]))
    events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
    cumulative, gate_count, reached = Decimal(0), 0, False
    for event in events:
        if event["event"] == "submit":
            assert not reached and cumulative < target, "Submission after the CPU gate"
        elif event["event"] == "feedback":
            cumulative += cpu_by_run[event["run_id"]]
            reached = reached or cumulative >= target
        elif event["event"] == "cpu_submission_gate_closed":
            gate_count += 1
            assert event["reason"] == "cpu_budget_reached" and reached
            assert math.isclose(float(cumulative), event["accumulated_simulator_cpu_seconds"], abs_tol=1e-6)
    assert reached and gate_count == 1
    assert math.isclose(float(cumulative), summary["accumulated_simulator_cpu_seconds_all_attempts"], abs_tol=1e-6)
    prefix, prefix_cpu = [], Decimal(0)
    for row in results:
        if prefix_cpu + cpu_by_run[row["run_id"]] > target: break
        prefix_cpu += cpu_by_run[row["run_id"]]
        prefix.append(row)
    assert prefix and len(prefix) < len(results)
    with (run / "coverage_curve.csv").open(newline="") as handle:
        reader = csv.DictReader(handle)
        curve_fields, curve = reader.fieldnames, list(reader)
    with (run / "budget_coverage_curve.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=curve_fields)
        writer.writeheader()
        writer.writerows(curve[:len(prefix)])
    endpoint = {"status": "pass", "cpu_budget_seconds": float(target), "cpu_budget_hours": float(target / 3600),
                "budget_prefix_completed": len(prefix), "budget_prefix_cpu_seconds": float(prefix_cpu),
                "unspent_before_next_complete_feedback_seconds": float(target - prefix_cpu),
                "budget_covered_bins": prefix[-1]["accumulated_covered"],
                "budget_coverage_percent": prefix[-1]["accumulated_covered"] / 4507 * 100,
                "budget_prefix_wall_seconds": float(curve[len(prefix)-1]["wall_seconds"]),
                "actual_completed_including_drain": len(results),
                "actual_cpu_seconds_including_drain": float(cumulative),
                "actual_coverage_bins_including_drain": summary["final_covered_bins"],
                "over_budget_cpu_seconds_including_drain": float(cumulative - target),
                "excluded_crossing_and_drain_feedback_count": len(results) - len(prefix),
                "scoring": "last complete feedback at/below target; hold post-step to target, no linear interpolation",
                "full_reference_summary_sha256": sha(full / "summary.json"),
                "all_other_methods_untouched": True}
    write(run / "cpu_budget_audit.json", endpoint)
    # All attempts first: preserve and validate the complete drained experiment.
    union_tool = root / "scratch/stage08_v22_inputs_20261110/audit_stage08_urg_union_v22.py"

    def merge(view, destination):
        subprocess.run([sys.executable, str(union_tool), "--root", str(root), "--run-dir", str(view),
                        "--output-dir", str(destination)], check=True)
        assert read(destination / "union_audit.json")["status"] == "pass"

    all_union = run.with_name(run.name + "_all_urg_union")
    merge(run, all_union)
    shutil.copyfile(all_union / "union_audit.json", run / "union_audit.json")
    # The scoring view links original VDBs; never copies or alters their data.
    view = run.with_name(run.name + "_budget_view")
    view.mkdir(exist_ok=False)
    (view / "batches").symlink_to(run / "batches", target_is_directory=True)
    shutil.copyfile(run / "protocol.json", view / "protocol.json")
    write(view / "run_results.json", prefix)
    accepted_ids = {r["run_id"] for r in prefix}
    with (run / "vectors.csv").open(newline="") as source, (view / "vectors.csv").open("w", newline="") as dest:
        reader, writer = csv.reader(source), csv.writer(dest)
        writer.writerow(next(reader))
        writer.writerows(row for row in reader if int(row[0]) in accepted_ids)
    subset = dict(summary)
    subset.update(submitted=len(prefix), completed=len(prefix), accepted=len(prefix),
                  final_covered_bins=endpoint["budget_covered_bins"],
                  final_coverage_percent=endpoint["budget_coverage_percent"],
                  accumulated_simulator_cpu_seconds_all_attempts=float(prefix_cpu),
                  new_bins_beyond_initial=endpoint["budget_covered_bins"]-508,
                  accepted_simulator_cpu_seconds=float(prefix_cpu))
    write(view / "summary.json", subset)
    write(view / "audit.json", {"status": "pass", "scope": "strict complete prefix of independently audited real run",
          "source_event_vector_audit_sha256": sha(run / "audit.json"),
          "source_cpu_budget_audit_sha256": sha(run / "cpu_budget_audit.json")})
    budget_union = run.with_name(run.name + "_budget_urg_union")
    merge(view, budget_union)
    shutil.copyfile(budget_union / "union_audit.json", run / "budget_union_audit.json")
    exported = root / "evidence" / run.name
    export_run(run, exported)
    for name in ("cpu_budget_audit.json", "budget_union_audit.json", "budget_coverage_curve.csv",
                 "cpu_budget_state.json", "executed_schedule.json"):
        shutil.copyfile(run / name, exported / name)
    write(exported / "preregistration.json", read(work / "preregistration.json"))
    (exported / "README.md").write_text(
        "# RandomSelection Full CPU budget comparison\n\n"
        f"Reference Full budget: {float(target):.8f} simulator CPU seconds ({float(target / 3600):.6f} hours).\n\n"
        f"Budget-scored complete feedback: {len(prefix)}; coverage: {endpoint['budget_covered_bins']}/4507 "
        f"({endpoint['budget_coverage_percent']:.6f}%). Last complete CPU: {float(prefix_cpu):.4f} s.\n\n"
        f"Actual completed including crossing/drain: {len(results)}; CPU {float(cumulative):.4f} s. "
        f"Excluded feedback: {len(results)-len(prefix)}. All attempts retained; zero failures/retries.\n\n"
        "Fresh frozen39 input, catalog17, seed42, 10 workers, unchanged V31 simv/Random sampler. "
        "No count cap. Smoke is separate and excluded. Crossing/drain feedback is never credited at the common CPU endpoint.\n\n"
        "Event/vector/reward/arm/raw-UVM/raw-CPU audits and two independent URG unions pass. "
        "Raw VDBs, binaries and full logs remain on the school server.\n", encoding="utf-8")
    # Export whitelist above contains no absolute raw paths. Confirm before hash.
    for path in exported.iterdir():
        if path.suffix in {".json", ".jsonl", ".csv", ".md"}:
            assert str(root) not in path.read_text(), ("unsanitized export", path.name)
    manifest(exported)
    print("CPU_BUDGET_AUDIT_PASS", json.dumps(endpoint), flush=True)


if __name__ == "__main__": main()
