import json
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
import unittest

from cpu_budget_loop import run_cpu_budget, patch_adapter, patch_auditor


class FakeRunner:
    def __init__(self, root, cost=1, failed_at=None):
        from collections import Counter, deque
        self.result_dir = root
        self.test_config = SimpleNamespace(parse_test_identifier=lambda name: {"name": name})
        self.submitted = self.completed = self.failed = self.active = 0
        self.active_sequence_count = Counter()
        self.recent_sequence_history = deque()
        self.completed_run_history = []
        self.first_submit_time = None
        self.cost, self.failed_at = cost, failed_at
        self.events = []

    def setup_result_directory(self): pass
    def flush_runtime_logs(self): pass
    def generate_final_report(self): pass
    def record_successful_ucb_feedback(self, result, context, info): pass
    def get_current_coverage_stats(self): return 1, 508, 4507, None
    def emit(self, name, **kwargs): self.events.append((name, kwargs))

    def submit_next_test(self, executor, run_id, config, arm, target, seed):
        import time
        if self.first_submit_time is None: self.first_submit_time = time.time()
        self.submitted += 1
        self.active += 1
        result = {"run_id": run_id, "simulator_cpu_seconds": self.cost,
                  "status": "failed" if run_id == self.failed_at else "success"}
        return executor.submit(lambda: result), {"test_identifier": arm}

    def process_completed_run(self, result, context):
        self.completed += 1
        self.active -= 1
        self.failed += result["status"] != "success"
        return {}


class BudgetTests(unittest.TestCase):
    def run_fake(self, budget, workers, cost=1, failed_at=None):
        with tempfile.TemporaryDirectory() as td:
            args = SimpleNamespace(method="RandomSelection", seed=42,
                                   cpu_budget_seconds=budget, workers=workers, result_dir=Path(td))
            runner, seeds, schedule = FakeRunner(Path(td), cost, failed_at), [], []
            run_cpu_budget(runner, args, seeds, schedule, [str(i) for i in range(17)])
            state = json.loads((Path(td) / "cpu_budget_state.json").read_text())
            return runner, seeds, schedule, state

    def test_no_1000_count_cap_and_exact_rng_prefix(self):
        runner, seeds, schedule, state = self.run_fake(1005, 1)
        self.assertEqual(runner.completed, 1005)
        seed_rng, sel_rng = random.Random(42), random.Random(42)
        self.assertEqual(seeds, [seed_rng.randint(1, 2**31-1) for _ in seeds])
        self.assertEqual(schedule, [sel_rng.choice([str(i) for i in range(17)]) for _ in schedule])
        self.assertEqual(state["status"], "completed")

    def test_drain_in_flight_and_no_refill_after_gate(self):
        runner, seeds, schedule, state = self.run_fake(10.5, 4)
        self.assertEqual(runner.submitted, 14)
        self.assertEqual(runner.completed, 14)
        gate = runner.events[0][1]
        self.assertEqual(gate["completed"], 11)
        self.assertEqual(gate["in_flight"], 3)

    def test_failure_stops_and_is_preserved(self):
        runner, seeds, schedule, state = self.run_fake(100, 1, failed_at=2)
        self.assertEqual(runner.completed, 3)
        self.assertEqual(runner.failed, 1)
        self.assertEqual(state["status"], "incomplete")

    def test_missing_cpu_is_not_free_budget(self):
        runner, seeds, schedule, state = self.run_fake(100, 1, cost=None)
        self.assertEqual(runner.completed, 1)
        self.assertEqual(state["stop_reason"], "failure_preserved_no_retry")

    def test_source_patches_leave_backend_unchanged(self):
        tools = Path(__file__).resolve().parents[1] / "tools"
        before = (tools / "run_stage09_v30.py").read_text(encoding="utf-8")
        after, changes = patch_adapter(before)
        self.assertEqual(len(changes), 9)
        for method in ("run_single_test", "process_completed_run", "submit_next_test"):
            a = before.index("        def " + method)
            b = before.index("\n        def ", a + 1)
            self.assertIn(before[a:b], after)
        patch_auditor((tools / "audit_stage09_v30.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
