# 17test Random 与 Full 的 CPU 预算对照

用户于 2026-12-03 要求仅重新运行 Random，不再按 1000 次停止，改为与原 Full 相同的累计 simulator CPU 时间。旧六方法、旧结果和 4test 数据保留。

原 Full `stage09_17test_v31_Full_full1000_20261125`：1000 次、0 失败、4124/4507（91.5021078%），累计 simulator CPU 228945.62000000005 秒，即 63.5960056 小时。不是墙钟时间，也不含 URG 和调度器的 CPU。

新 Random 从冻结的 39 条初始语料（508/4507）重新开始，使用同一 V31 simv、17 个 test 的 catalog 顺序和官方 plusargs、seed 42、10 workers、关闭 steering、无重试。test 选择和仿真 seed 分别用原来的独立 `random.Random(42)` 序列，按 run_id 延伸，不设次数上限。

准备器只在独立目录生成 adapter：原 `run_single_test`、`process_completed_run`、`submit_next_test` 完全保留。新循环仅修改停止条件和按需延伸随机序列。所有源码和输入在 smoke 前冻结哈希。先执行 300 CPU 秒 smoke，并通过事件、向量、UVM、CPU 和独立 URG 合并门禁，再执行正式预算；smoke 不计入正式曲线。

当已完成反馈的累计 CPU 首次达到预算时，停止新增提交，保留并收尾在途任务。以累计 CPU 不超过预算的最长完整反馈前缀计分，阶梯保持至共同终点；越过预算的那次和随后收尾反馈不计入同预算覆盖率。报告同时列出预算内次数、实际全部次数、最后完整反馈 CPU、剩余预算和超预算收尾消耗，不能把超预算覆盖免费记入终点，不能拉伸旧曲线或线性插值覆盖率。

若出现失败或缺失/非正 CPU，停止新增提交并保留证据，不自动重试。正式验收要求零失败，原有事件/向量/奖励/test ID 审计、逐原始 UVM 日志和 CPU 复核，以及实际全量和预算内前缀两次独立 URG 合并均通过。原始日志、VDB 和 simv 不导出；仅脱敏证据可入库。

服务器工作目录：`scratch/stage09_17test_random_cpu_match_20261203_v2`。
结果分别写 `runs/stage09_17test_random_cpu_match_20261203_v2_smoke` 和 `_formal`；脱敏证据写同名 `evidence` 目录。`workflow_status.json` 和每轮 `cpu_budget_state.json` 是本实验的状态来源，不能读旧矩阵的陈旧状态代替。原后端的进度日志仍打印旧的名义 1000 分母，实际停止只由新的 CPU 门禁控制。

第一次服务器预检因一处进度日志修改触发函数逐字节一致性检查而停止，尚未启动任何仿真。已撤回日志修改，在独立 v2 工作目录重新冻结并运行；失败的预检目录保留。

本文为运行前协议，不表示正式仿真已经完成。真实结果以审计产物为准。
