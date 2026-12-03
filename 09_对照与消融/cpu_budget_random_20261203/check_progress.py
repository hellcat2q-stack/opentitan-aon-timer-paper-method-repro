"""Read only the CPU-matched Random workflow; emit no private server paths."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import time

p = argparse.ArgumentParser()
p.add_argument("--root", type=Path, required=True)
a = p.parse_args()
name = "stage09_17test_random_cpu_match_20261203_v2"
work = a.root / "scratch" / name
workflow = json.loads((work / "workflow_status.json").read_text())
result = {"observed_at_server": datetime.now().astimezone().isoformat(),
          "workflow": workflow, "work_name": name}
for phase in ("smoke", "formal"):
    run = a.root / "runs" / (name + "_" + phase)
    for filename in ("cpu_budget_state.json", "summary.json", "cpu_budget_audit.json"):
        path = run / filename
        if path.exists():
            value = json.loads(path.read_text())
            result[phase + "_" + path.stem] = value
    state = result.get(phase + "_cpu_budget_state")
    if state:
        state["seconds_since_feedback"] = time.time() - state["observed_at_epoch"]
        state["cpu_budget_percent"] = state["cpu_seconds"] / state["cpu_budget_seconds"] * 100
        state["coverage_percent"] = state["coverage_bins"] / state["denominator"] * 100
        simv_count = 0
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                if proc.stat().st_uid != os.getuid(): continue
                command = (proc / "cmdline").read_bytes().split(b"\0")
                if command and command[0].endswith(b"/simv") and str(run).encode() in b" ".join(command):
                    simv_count += 1
            except (PermissionError, FileNotFoundError, ProcessLookupError): pass
        state["observed_active_simv_processes"] = simv_count
output = json.dumps(result, indent=2, allow_nan=False).replace(str(a.root), "<ROOT>").replace(str(a.root.parent), "<SERVER_HOME>")
print(output)
