# NOVA 的 VCS 分布参数贝叶斯优化适配

这是新方法 `NOVABayesDistVCS`，不是论文 VeriSim 的 solver 分支接口复现，也不是 SAASBO。原 NOVASelectionVCS 和旧六方法均保留。

## 预注册协议（2026-11-29）

- DUT / scoreboard / coverage 定义沿用最终修复 V31，不改 RTL 和覆盖分母；仍用 39 条初始语料、508/4507 bins、751 个冻结簇和完整 17 个 test ID。
- 新 build 只给 base sequence 添加受 plusarg 控制的 `dist`：四个布尔字段（initial_lc_escalate_en、wdog_regwen、initial_sleep_mode、aim_bite）的 1 权重，以及 gap 落在 1–3 的权重。所有权重限定 5–95，不扩大原阈值安全域。默认关闭，并用 constraint_mode 关闭新增约束。原 smoke 的 pause 配置流程不改。
- prescaler 官方重写父类 thold_count_c，gap 在该类中原本无约束且不用于配置 DUT，因此不对 prescaler 添加 gap 分布，也不把它的未使用 gap 当非法。其余类的 gap 仍限定在原 1–10 范围。四个布尔量的实际作用随序列而异；不声称每个参数在每个 test 中都有效。
- 全局训练 16 组参数；每组固定 8 次仿真：smoke、prescaler、jump、stress_all 各两次，仿真 seed 来自 seed42 的同一提交序列。前 6 组探索，后 10 组 GP/EI。不同候选使用连续且不重复的 seed；这是带噪窗口估计，不声称精确求解概率。
- 每个候选的目标只由该固定窗口的簇命中计数计算，与全局不断增长的新增覆盖并集无关。均匀簇占用模型是代理目标，不保证最终覆盖优于其他方法。
- 训练 128 次计入正式 1000 次预算；其覆盖反馈也加入 NOVA 历史及总覆盖曲线。剩余 872 次用既有 NOVA 选择器连续补位、最多 10 workers，使用已冻结的全局最佳参数。
- 模型采用 CPU 上低维 RBF Gaussian process + Expected Improvement，超参数在预设网格按边际似然选择。单独记录模型训练/选参 CPU 与 walltime；仿真总 CPU 包含全部训练和正式尝试，墙钟从首次提交开始。
- CSR/common 等没有这些物理随机字段的序列保持原分布；common 派生的 stress 子序列仍可接收参数。17 个 test 的身份和官方 run_options 不变。
- 不实现论文的 solver branching priority、SAASBO、SHAP 及逐簇微调，报告和图表必须使用本适配版名称。

## 验收和启动

先单测、独立编译及源文件完整性核验，再做关闭参数对照、极端权重的抽样生效/合法性检查，随后 smoke30、事件重放/原始 UVM/4507-bin 解析/独立 URG 合并审计。全部通过才启动正式 1000 次。

资格验证共 97 次，独立于正式预算：4 个原构建/关闭 BO 的配对、17 个入口身份验证、8 个初始低/高权重测试、64 个 smoke/jump 低/高权重验证（每组额外 32 次）。低/高权重各至少 30 条实际随机化记录，并核验四个布尔变量和两个 gap 分组的频率变化。

重编译 VCS 后，即使关闭新增约束，同一个 seed 的求解/随机轨迹也可能改变。因此保留逐 seed 原始计数差异，但不把“计数逐条相等”当语义等价标准。默认关闭的验收基于精确 source patch、constraint_mode 关闭、新增参数 telemetry、未改的 RTL/scoreboard/覆盖定义及真实 UVM 测试。不能声称与旧 simv 逐位随机轨迹相同。原 33 次 pilot 若全部真实 PASS、仅被过严的跨构建随机轨迹检查拒绝，可以在独立目录逐条重读原始证据复核后复用，再补 64 次验证；不复用失败或未完成的仿真。

若续跑本身仅因元数据写入错误停止，也可从逐次 execution.json 恢复连续的成功前缀；必须保持原 run ID、seed、参数和 simulator，复核全部原日志、CPU、命令、覆盖身份和 SHA256。失败、不完整或非连续的前缀拒绝复用；不能借续跑替换 seed 或重试失败样本。

smoke 和资格验证成本单独披露，不能混入正式结果或冒充免费 BO 训练。失败保留现场并停止新增提交，不更换 seed、重试凑数或覆盖旧目录。所有现场路径和哈希写入服务器实验目录，GitHub 只提交脱敏证据。
