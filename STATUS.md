# PEM 当前进度 · 2026-12-29

[PEM v0.7.0](plugin/docs/DETAIL.zh.md) 已落地免事前逐条审批的自主记忆架构：分层触发 + 合并/覆盖提取、去手工领域词表的 BM25 粗排 + 默认 `auto` 轻量语义精排、任务前 + 工具报错后双时机紧凑注入，以及冲突熔断/时间衰减治理。本次未操作 Desktop 重载或日常记忆库。

## 离线验证

- 39 项单元测试、19 项插件集成测试和 1 项 DSH 0.4.0-rc.1 原生端到端测试通过。覆盖明确确认、上下文隔离、否定反馈、限频、去重、审批与失败保护。
- [原生测试](experiments/autonomous/tests/test_plugin.py) 的本机结果在 `experiments/autonomous/runs/plugin-3xk1823j/summary.json`。11 个独立任务，4 次提取，7 次跳过。共 21 次模拟请求、3,415 个模拟 Token，任务耗时合计 10.098 秒，付费调用 0 次。四类候选分别来自改参后成功、纯文本方法、重复失败和用户纠错。只有相关的南仓任务收到库存提示。
- 初次模拟服务解析消息格式失败，修复后又发现库存提示误入发票任务。原始结果分别在 `plugin-p_ssjf3d`、`plugin-nvsi1k5p`。已针对通用动词和复述误判增加回归测试。

触发次数来自设计用例。模拟模型按脚本返回内容，不能据此推断真实节费幅度、经验质量或任务收益。实际 Desktop 加载与真实使用尚待验证。

## 原生四任务试验入口

[原生四任务脚本](experiments/autonomous/native_pilot.py)替代旧 Python 原型用于真实试验。两项新增离线回归通过，模拟完整流程仅 B_ON 收到经验，普通读取以 stopped:A 停止。结果在 experiments/autonomous/runs/native-mock-20261229T081017090956Z 和 native-mock-20261229T081037235620Z。

## v0.6.0 首次真实四任务试验

[原始摘要](experiments/autonomous/runs/native-live-20261229T081149778144Z/summary.json)。DeepSeek-V4.1-Flash，12 个主任务步骤及 1 次提取，合计 57,907 Token、76.03 秒（含提取）。A 得 23，自动提取 1 条正确的库存操作顺序，但提取证据仅目录、汇总表和回答，未直接包含规则、明细。B 两组均 41，工具调用均 4 次且顺序相同，ON 确认送达，多 1,085 Token，采纳和收益未证实。C 答对 R308，却收到库存经验。冻结库离线复现仅“当前”同时命中适用条件与前提；去掉该词后 C 不召回、B 仍召回。下一步优先离线检查单词跨字段误召回和关键证据遗漏，暂不重跑模型。

## v0.6.1 修复

[冻结回放](experiments/autonomous/replay_fix.py)结果在 experiments/autonomous/runs/replay-c00nq3m8/summary.json。A 的工具证据由目录、汇总改为规则、明细、汇总，含回答的证据由 1260 增至 2003 字符。沿用旧经验，B 保留、C 排除。42 项单元测试、19 项集成测试通过。已按授权更新项目插件源码，未重载 Desktop，未写正式库。新模型提取效果待测。

## 扩展收益试验待用户执行

[入口与判据](experiments/autonomous/README.md)。v0.6.1 同步后三项原生模拟回归通过。用户选择 1 次学习、6 题 × 无提示/通用提醒/具体经验，最多提取一次。4 题同口径与 2 题反转口径分别计分。完整模拟验证通过，19 个独立会话、23 次模拟请求、6095 模拟 Token，任务耗时共 17371 ms。见 experiments/autonomous/runs/benefit-mock-20261229T082251678932Z/summary.json。改善和退化由脚本预设，仅验证流程。真实结果待查 runs/benefit-live-*/summary.json。

## 扩展真实试验在 A 停止

[原始摘要](experiments/autonomous/runs/benefit-live-20261229T082415705591Z/summary.json)。A 正确 23，4 次工具调用成功，3 步、14,392 Token、15.21 秒。原生触发器未识别“复核结果：核算正确”，weak_signal，提取调用 0，18 次测试均未执行。[隔离回放](experiments/autonomous/replay_signal.py)用原回答验证候选规则，原版跳过、修复版 verified_method，规则、明细和汇总均在证据中，4 个正例与 9 个反例通过。见 experiments/autonomous/runs/signal-9e_purh4/summary.json。未修改正式触发器，未重跑模型，尚无收益数据。

## 分层触发设计（未合入）

用户决定不合入“核算正确”的局部修复。[分层触发与免逐条审核设计](experiments/autonomous/layered/README.md)及离线策略原型已完成，后续补充了只读工具扩展/元数据覆盖、2400 字符截断阈值及截断证据降级 `observe`（仍不入自动召回），8 项测试通过。两次历史 A 均进入待判断，节费版跳过单次教室查询。见 experiments/autonomous/runs/layered-u2j3kq23/summary.json。未修改正式插件或日常库。

## 分层触发隔离收益试验（天花板无法区分）

- **1a 冻结轨迹预检**：[summary.json](experiments/autonomous/runs/layered-preflight-live-20261229T090151103505Z/summary.json)。复用 `benefit-live-20261229T082415705591Z/A` 发 1 次提取调用（2,415 Token、20.7 秒），生成 `layered-v1` `trial` 候选，T1–T6 6/6 命中、教室题 0 误召回。
- **1b 隔离副本完整三臂对照**：[summary.json](experiments/autonomous/runs/benefit-layered-live-20261229T090547930101Z/summary.json)。DeepSeek-V4.1-Flash，19 个独立会话全部完成、0 报错，共 57 步、273,611 Token、214.52 秒。A 答对并提取 1 条 `trial` 候选（2,858 Token、24.19 秒），教室题 0 误召回。主指标三组全对：`OFF` 6/6（同口径 4/4、例外 2/2）、`GENERAL` 6/6、`PEM` 6/6，按预判据记为**无法区分（天花板效应）**。反转口径 T5–T6 收到旧经验后零退化。三组均 18 步，工具调用 `PEM` 24 次 vs `OFF`/`GENERAL` 各 25 次；`PEM` 6 题合计 87,693 Token（比 `OFF` 84,007 多 +3,686，约 +614/题；比 `GENERAL` 84,800 多 +2,893）。
- **结论与观察**：分层触发端到端链路与反转口径安全性跑通，但当前合成库存题规则明写在 3 个小文件中，无经验基线已 100% 答对，无法检验经验收益；另发现 `checks` 仍易夹带 A 题具体样例数值（D1/23），待后续收紧提取提示。下一步需转向基线会真实犯错/试错的任务，并同步在跨领域轨迹上验证分层触发的控费与 `skip` 率。

## v0.7.0 免审自主架构落地（离线与原生模拟全通）

- **正式插件实现**：经用户确认，已更新 `DECISIONS.md` 与 `plugin/` 至 `0.7.0`（核心文件：`lifecycle.js`、`schema.js`、`storage.js`、`search-result.js`、`retrieval.js`、`autonomous/policy.js`、`autonomous/learn.js`、`autonomous/recall.js`、`autonomous/index.js` 及工具/文档）。
- **端到端验证**：
  - 21 项单元测试（`plugin/test/*.test.js`）与 10 项插件集成测试（`plugin/integration/tools.test.js`）全通；
  - 真实 DSH 0.4.0-rc.1 原生端到端测试（[test_plugin.py](experiments/autonomous/tests/test_plugin.py)）通过，结果在 `experiments/autonomous/runs/plugin-v07-s31yywex/summary.json`（10 个独立任务、0 付费调用、10.22 秒）：覆盖免审提取（`active`/`observe`）、`rerank: auto` 精准注入与 `null` 拒注、孤立单次只读/短文本节费跳过、**真实 DSH 非首步 `on_error` 报错避坑注入**、`merge`（版本 1→2）与 `supersede`（停用旧条并激活新条），以及跨工作区隔离。
- **下一步**：构建 Phase 3 跨领域真实评测集（含常规搬砖控费集测 `skip` 率与 `rerank` 成本，以及基线会真实踩坑/试错的排错与跨轮纠错任务测真实收益），尚未执行真实付费模型验证或 Desktop 重载。
