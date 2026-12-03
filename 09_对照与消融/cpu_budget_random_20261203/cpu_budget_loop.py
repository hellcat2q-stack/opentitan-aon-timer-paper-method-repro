"""CPU stopping for the frozen Stage09 Random backend; no count stopping."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
from pathlib import Path
import random
import time


def write(path, data):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def completion_status(runner, args):
    return ("completed" if runner.cpu_stop_reason == "cpu_budget_reached"
            and runner.failed == 0 and runner.completed == runner.submitted
            else "incomplete")


def run_cpu_budget(runner, args, seeds, schedule, pool):
    """Keep original workers/feedback, extend the two independent RNG streams.

    The first feedback that reaches/exceeds the CPU budget closes submission.
    Already submitted jobs drain and retain all artifacts. A separate auditor
    scores only the complete feedback prefix at/below the reference budget.
    """
    assert args.method == "RandomSelection" and args.cpu_budget_seconds > 0
    assert not seeds and not schedule
    seed_rng, selection_rng = random.Random(args.seed), random.Random(args.seed)
    runner.cpu_stop_reason = None
    runner.wall_start_time = time.time()
    runner.setup_result_directory()
    futures, cpu_values = {}, []
    cpu_total = 0.0

    def submit(executor):
        run_id = runner.submitted
        seeds.append(seed_rng.randint(1, 2**31 - 1))
        schedule.append(selection_rng.choice(pool))
        arm = schedule[run_id]
        config = runner.test_config.parse_test_identifier(arm)
        future, context = runner.submit_next_test(executor, run_id, config, arm, None, seeds[-1])
        assert context["test_identifier"] == arm
        futures[future] = context
        runner.active_sequence_count[arm] += 1
        runner.recent_sequence_history.append(arm)

    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        for _ in range(args.workers):
            submit(executor)
        while futures:
            future = next(as_completed(tuple(futures)))
            context = futures.pop(future)
            arm = context["test_identifier"]
            runner.active_sequence_count[arm] -= 1
            result = future.result()
            info = runner.process_completed_run(result, context)
            runner.record_successful_ucb_feedback(result, context, info)
            runner.completed_run_history.append({"test_identifier": arm, "result": result})
            cpu = result.get("simulator_cpu_seconds")
            valid_cpu = isinstance(cpu, (int, float)) and math.isfinite(cpu) and cpu > 0
            if valid_cpu:
                cpu_values.append(cpu)
            cpu_total = math.fsum(cpu_values)
            if runner.cpu_stop_reason is None:
                if not valid_cpu or runner.failed:
                    runner.cpu_stop_reason = "failure_preserved_no_retry"
                elif cpu_total >= args.cpu_budget_seconds:
                    runner.cpu_stop_reason = "cpu_budget_reached"
                if runner.cpu_stop_reason:
                    runner.emit("cpu_submission_gate_closed", reason=runner.cpu_stop_reason,
                                accumulated_simulator_cpu_seconds=cpu_total,
                                cpu_budget_seconds=args.cpu_budget_seconds,
                                submitted=runner.submitted, completed=runner.completed,
                                in_flight=runner.active)
            runner.flush_runtime_logs()
            state = {"status": "draining" if runner.cpu_stop_reason else "running",
                     "submitted": runner.submitted, "completed": runner.completed,
                     "failed": runner.failed, "active": runner.active,
                     "coverage_bins": runner.get_current_coverage_stats()[1],
                     "denominator": 4507, "cpu_seconds": cpu_total,
                     "cpu_hours": cpu_total / 3600,
                     "cpu_budget_seconds": args.cpu_budget_seconds,
                     "stop_reason": runner.cpu_stop_reason,
                     "wall_seconds": time.time() - runner.first_submit_time,
                     "observed_at_epoch": time.time()}
            write(args.result_dir / "cpu_budget_state.json", state)
            if runner.cpu_stop_reason is None:
                submit(executor)
    runner.flush_runtime_logs()
    runner.generate_final_report()
    state.update(status=completion_status(runner, args), active=0)
    write(args.result_dir / "cpu_budget_state.json", state)
    write(args.result_dir / "executed_schedule.json",
          {"seed": args.seed, "seeds": seeds, "random_sequence_schedule": schedule})


def patch_adapter(source):
    """Fail closed if frozen adapter text changes; leave backend methods intact."""
    changes = []

    def replace(old, new):
        nonlocal source
        assert source.count(old) == 1, (old[:100], source.count(old))
        source = source.replace(old, new, 1)
        changes.append(old)

    replace('import numpy as np',
            'from cpu_budget_loop import run_cpu_budget, completion_status\nimport numpy as np')
    replace('    args = parser.parse_args()',
            '    parser.add_argument("--cpu-budget-seconds", type=float, required=True)\n'
            '    parser.add_argument("--reference-full-summary", type=Path, required=True)\n'
            '    args = parser.parse_args()\n'
            '    if args.method != "RandomSelection" or not 0 < args.cpu_budget_seconds < float("inf"):\n'
            '        parser.error("finite positive CPU budget and RandomSelection required")')
    replace('seed_list = [rng.randint(1, 2**31 - 1) for _ in range(args.submissions)]', 'seed_list = []')
    replace('random_schedule = [selection_rng.choice(sequences) for _ in range(args.submissions)]', 'random_schedule = []')
    replace('"budget": args.submissions, "logical_batch_size": args.batch_size,',
            '"budget": None, "budget_type": "simulator_cpu_seconds",\n'
            '        "cpu_budget_seconds": args.cpu_budget_seconds,\n'
            '        "reference_full_summary_sha256": sha(args.reference_full_summary),\n'
            '        "rng_extension": "independent random.Random(seed) streams: randint(1,2**31-1), choice(sequence_pool); extend by run_id without count cap",\n'
            '        "stop_rule": "close submissions at first completed-feedback CPU >= budget; drain in-flight; score complete feedback prefix <= budget; hold its step to common endpoint",\n'
            '        "logical_batch_size": args.batch_size,')
    replace('"logical_batches": args.submissions // args.batch_size, "workers": args.workers,',
            '"logical_batches": None, "workers": args.workers,')
    replace('"status": "completed" if self.completed == args.submissions else "incomplete",',
            '"status": completion_status(self, args),')
    replace('    runner.run_all_batches()',
            '    run_cpu_budget(runner, args, seed_list, random_schedule, sequences)')
    replace('    return 0 if runner.completed == args.submissions else 1',
            '    return 0 if completion_status(runner, args) == "completed" else 1')
    compile(source, "cpu_adapter", "exec")
    return source, changes


def patch_auditor(source):
    # Retain all original event/vector/reward/identity checks. Count/seed-list
    # checks now regenerate the unbounded deterministic streams independently.
    replacements = [
        ('    n = protocol["budget"]',
         '    assert protocol["budget"] is None and protocol["budget_type"] == "simulator_cpu_seconds"\n'
         '    n = summary["completed"]\n'
         '    seed_rng = random.Random(protocol["seed"])\n'
         '    expected_seeds = [seed_rng.randint(1, 2**31 - 1) for _ in range(n)]'),
        ('protocol["seeds"][run_id]', 'expected_seeds[run_id]'),
        ('assert protocol["random_sequence_schedule"][run_id] == event["sequence"]',
         'assert protocol["random_sequence_schedule"] == []'),
    ]
    for old, new in replacements:
        expected = 2 if old == 'protocol["seeds"][run_id]' else 1
        assert source.count(old) == expected, (old, source.count(old))
        source = source.replace(old, new)
    compile(source, "cpu_auditor", "exec")
    return source
