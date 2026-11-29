# 2026-11-30 NOVA 适配修复与独立重跑

旧版正式结果1817/4507（40.3151%）及原始现场保留。本目录记录用户授权的排查、修正和新批次，不把诊断历史回放当成新仿真结果。

## 诊断证据

- `old_run_diagnosis.json`：逐事件读取旧1000次正式数据；872次选择中837次指向跨多种覆盖结构的category_0，295次选择CSR随机复位、131次选择CSR bit bash、123次选择TL integrity；训练后jump/prescaler各0次。
- `direction_diagnostic.json`：旧历史每10次抽查84次、使用相同ensemble，只改单向距离后81次仍偏向TL integrity。说明只把距离改成正方向仍未解决混合结构问题，不能据此声称修复完成。
- `structural_diagnostic.json`：旧run200前缀上，结构拆分＋正命中证据约束把候选从intr_test转为jump；此前intr_test未命中看门狗目标却有高对称分。此文件只验证选择语义，不预测新覆盖率。

## 修正与比较口径

修正预注册见 `../../README.md` 与 `../../config.json`：保留parent751映射，按covergroup/kind/point划分2048评分视图；只对正命中向量算类别分；目标连续20个完成尝试无新增时轮换；冷启动不重复在途任务；BO用固定初始mask后的逐次不同bin命中统计，并按test/当前目标视图选择已测量参数。

17个test、原初始39条、508/4507、seed42、正式1000提交（128训练＋872选择）及10worker上限保持。相同simv已核对；RTL/scoreboard/覆盖模型、SV合法域均未修改。新smoke仍30次，分配8训练＋22选择，以实际执行修正评分。

旧数据用于诊断并指导本地适配修正；这是多个相关改动的探索性重跑，尚不是单变量消融或独立holdout结果。不会预先宣称优于随机或论文原版。

## 实际启动

2026-11-30 01:59:27（北京时间）启动独立工作流，原97条物理资格验证原始日志/哈希/参数/4507-bin身份复核通过；15项行为检查通过，随后进入smoke30。最新现场状态见 `observed.json` 与 `smoke30_progress.json`。

服务器新目录：`<ROOT>/scratch/nova_bo_corrected_17test_20261130/`。仍用 `<ROOT>/scratch/nova_bo_build_20261129_r3/`，simv SHA256为`0b052965c3946bdb3cb6eedaae88bd9a6021892a0737ff179789c7be09b42777`。旧目录和原结果不覆盖。

smoke30须完整事件重放、原始UVM/参数/seed/向量/CPU核验及独立URG合并通过，且真实执行过修正评分，才启动formal1000。失败停止新增提交，保留现场，无自动retry或换seed。详细仿真状态和后续正式启动证据将另行记录。
