# PEM 实验进度

2026-12-28 · 正式插件 v0.4.2 · [实验编号、旧称与脚本对照](EXPERIMENTS.md)

| 方向 | 已有证据 | 尚未验证 |
|---|---|---|
| E1 经验提取 | 脚本触发后，8/8 个有证据的会话产生候选 | Agent 能否自主决定何时学习，经验能否直接入库 |
| E2 经验召回 | 原版 Top 3 命中 6/8，无适用经验时误返回 44/52 | 主动检索行为与独立样本上的表现 |
| E3 经验迁移 | 分页配对减少查询，首步决策盲评三次持平 | 完整执行的成功率、负迁移与净收益 |

E3-04 AppWorld 当前主对照为 **W+P vs W**，已通过离线配对自检。尚未调用真实模型。E3-03 已跳过。付费调用、扩大范围或修改正式插件和记忆库前先确认。继续遵守 [AGENTS.md](AGENTS.md) 与 [DECISIONS.md](DECISIONS.md)。

## E1 经验提取

### E1-01 轨迹经验提取

10/10 结构通过；8/8 有证据会话提取；2/2 反例拒绝；14 条候选，62/62 引用可追溯。

[批量提取报告](experiments/reports/extraction/pilot04-review.md)中，14 条候选建议直接保留 6 条、修订 7 条、合并 1 条。引用可追溯不代表归纳正确。

### E1-02 候选经验审核

v1 逐条回放 13/14 有效、8/13 一致、96,077 Token；v2 14/14、9/14、87,814 Token；共同有效项一致均为 8/13。

[审核对照](experiments/reports/extraction/pilot04-review-v2-analysis.md)仅表示评审一致性，未写入正式 PEM。暂停审核提示词调优。

## E2 经验召回

### E2-01 关键词召回基线

同项目 13 个历史学习会话产生 21 条候选；65 条后续请求，56 条关键词命中；排除 5 条不明确，60 条可评估。

Top 3 有用经验覆盖 8/60；命中 6/8（75%）；精确率 5.0%；无适用经验请求误返回 44/52（84.6%）；1 条潜在冲突风险。

### E2-02 阈值与 IDF 对照

离线对照 30 组；原版加 0.02 阈值保留 6/8 命中，精确率 6.8%，误返回 36/52；IDF 单独使用无明显提升；时间切分效果不稳定。

现有检索容易返回无关经验，单纯减少 Top K 或增加 IDF 不足以解决。更严格阈值可减少误返回，但降低召回率。样本集中在一个项目，仅 8 条正例；标签是 DSH 判断，尚未执行后续任务验证实际收益。阈值依据本批样本探索得到，不能视为独立测试结果。

### E2-03 语义与混合召回

结果目录 `experiments/runs/semantic01/20261225T070615190867Z/`。脚本 semantic_trial.py。86 条文本，198 次本地向量编码，失败 0，4.244 秒，付费调用和 LLM Token 均为 0。中文模型 revision 1，96 字符分段后按长度加权平均。C 用余弦，D 与原版 Top 3 关键词分等权平均（其余关键词分置零）。前 40 条选保留各自全部命中的最高阈值。整批仍为开发集。

| 组别 | 命中 / 8 | 精确率 | 误返回 / 52 | 潜在冲突 | 后20命中 / 4 | 后20误返回 / 16 |
|---|---:|---:|---:|---:|---:|---:|
| A 原版 | 6 | 5.0% | 44 | 1 | 2 | 15 |
| B 关键词 0.02 | 6 | 6.8% | 36 | 1 | 2 | 14 |
| C 语义 | 1 | 2.4% | 15 | 1 | 0 | 6 |
| D 混合 | 4 | 36.4% | 6 | 1 | 1 | 4 |

comparison.json 和 rankings.json 显示去掉阈值后 C 仍仅命中 1/8，D 为 5/8。相对 B，D 在排序时丢失 65，阈值又过滤 134，所有组均漏掉 128、135。已有关键词 0.1 探索点同样命中 4/8，误返回 5/52，潜在冲突 0。当前方案未达到保留 6/8 的目标，暂不采纳。不能推广至其他模型或实际任务收益。

### E2-04 检索字段消融

结果目录 `experiments/runs/fields01/20261225T071004927431Z/`。11 组字段消融，剩余权重归一化，Top 3，60 条有效请求，耗时 0.553 秒，模型调用和 Token 均为 0。

固定阈值 0.02 时，仅去除 when 计分保住原 6/8 命中且减少误返回（36→31/52，消除 7、新增 2），精确率 6.8%→7.7%，潜在冲突仍为 1。后 20 条命中均 2/4，误返回 14→13/16。无阈值时误返回 44→40/52。请求 128 与 99.1 无分词重合；135 的 120.2 原排第 11，仅用前置条件时三条并列入选，但漏掉 54 和 65。

### E2-05 独立召回样本筛选

脚本 `experiments/retrieval/transfer02_inventory.py`，摘要 `experiments/runs/transfer02-inventory/20261225T071357051827Z/summary.json`。1.266 秒，0 模型调用、0 LLM Token。原索引 138 个会话无新增。108 个 pi-web 中 13 来源、82 目标（65 个有历史经验，余下 17 个在可用经验之前）、12 重复或问候、1 异项目。另 115 个暂存文件均为已知 ID。原批最晚结束时间 2026-05-11T12:37:12.577Z。

未用 Claude Code 26 个，分布在 20 个首请求目录，按同首目录与时间顺序初筛 7 对（6 个不同目标），仅 23→5 两端全程单目录；5 首条为命令格式，未做语义判断。目录相同不能确认用户身份。Trajector-SWE-20K-sample 的说明和抽样结构未提供可靠的同用户、同项目及起止时间信息，不混入本轮。

#### agent-traces 补核

原索引已覆盖 sessions/ 全部 30 条（Claude Code 28、Cursor 1、OpenCode 1）。README 说明 Parquet 是同源转换，文件元数据亦为 30 行；QA 不另计。上文“单目录”为保守初筛，不是工作区边界。17 的另两个目录均为首目录的子目录，首批核实了 23、5、17，涉及 2 个后续目标。其余配对也不能仅因目录变化排除或因路径相同认定同用户。用户确认 pi-web 无更多数据。

#### E2-05 首批初筛完成（2026-12-25）

`experiments/retrieval/transfer02_screen.py` 已将 7 对按 6 个目标分组并冻结。仅执行目标 5、17。目标 5 原始输出把两个编号填为示例 0，校验失败后保留 invalid，核对唯一配对与引用后仅修正编号，另存 offline-05.json，未重试。目标 17 单独完成。原始两次分别记录 4,288 和 4,177 Token。

汇总 `experiments/runs/transfer02-screen/20261225T072937171837Z/review-05-17/combined.json`。2 次提交，8,465 Token，29.745 秒。23→5 编号离线修复，23→17、5→17 原始校验通过（4,177 Token）。后两对可能同项目，三对均判断非重复，用户关联、复用步骤与适用性均 unknown。三个来源引用均仅指用户消息，不能证明实际操作或断定不可迁移。暂不纳入迁移验证。

### E2-06 主动召回

[E2-06 方案](experiments/reports/retrieval/natural01.md)在每页 20 条的 T 任务中取消检索提示。A 已完成，P 只准备了隔离工作区，未执行。

已用 `python3 -B -m experiments.retrieval.natural_audit A` 自动读取本地 DSH v4 会话并计分，详见 `experiments/reports/retrieval/natural01_A/{metrics.json,review.md}`。A 43/43 正确且已核验，4 次数据查询，取全前重复首页 1 次，取全后 0 次，13 步、12 次工具调用、27.311 秒、262,275 Token（缓存读取 250,496）。无 PEM 工具。原主要指标已无改善空间。保留 P 空工作区。DSH headless 支持从 stdin 传任务和进程工作目录，尚未验证与 Desktop 的工具、配置及 PEM 隔离等价。经验审批需单次授权。不能混用运行环境直接比较。pi-web 现有目录是轨迹和 QA，无对应历史项目快照。

## E3 经验迁移

### E3-01 分页任务近迁移

[两轮 R 配对](experiments/reports/transfer/paired01-02-results.md)中 A 关闭 PEM，C 明确提示检索。四次均导出 27/27。每轮查询次数从 6 降到 3，平均耗时从 16.63 秒升到 21.49 秒，总 Token 含缓存增加 32.2%。固定延迟实验 delay01_A、delay02_A 分别重复 0、3 页，两组 C 仅有夹具，未形成配对。

### E3-02 首步决策迁移

脚本 `experiments/transfer/decision_inventory.py`，摘要 `experiments/runs/decision-inventory/20261225T074846558924Z/summary.json`，方案 `experiments/reports/transfer/decision01-plan.md`。离线盘点 0 模型调用，0 Token。从 65 条筛出 43 条纯文本首步候选；仅首请求有标签，884 批有返回的操作不是独立样本。命中 65、134，潜在冲突 79，漏检 128、135；其余 38 条。

A 只看请求，P 另看原版 Top 3 经验正文。两组均禁用工具。每条独立生成两份方案，再随机隐藏组别盲评。历史首批操作仅提供局部事实，无客观首步金标准。

| 请求 | A / P / 评审 Token | 盲评 | 复核观察 |
|---|---:|---|---|
| 65 主题变量 | 1,426 / 2,082 / 2,061 | 平局 | P 额外检查语义映射和覆盖规则。评审把覆盖检查概括给两组，引用不足以支持这点 |
| 134 打包体积 | 1,360 / 2,289 / 2,917 | 平局 | 两组都检查依赖和体积，P 强调先记录基线 |
| 79 渲染分组 | 1,534 / 2,287 / 2,072 | 平局 | P 仍核查分组和顺序，未直接照搬旧间距做法 |

[汇总结果](experiments/reports/transfer/decision01-results.json)记录 9 次提交、59.81 秒、18,028 Token。A 共 4,320，P 共 6,658，评审共 7,050。54.1% 增幅只比较两组生成用量。已核对三组输入哈希、响应、匿名映射及引用 ID。单项见 `experiments/runs/decision01-<ID>/{summary,manifest,comparison}.json`。这三项定向样本只评估文本决策，无法测量主动检索、实际采用或执行中的负迁移。

### E3-03 关键决策点迁移

已跳过，仅保留设计草案。没有模型结果。

### E3-04 AppWorld 完整任务迁移

AppWorld 本地数据共 732 道题，244 个场景。train 90、dev 57、test_normal 168、test_challenge 417。

- [隔离自检](experiments/reports/transfer/phase0-summary.json)通过 5 项模拟测试。
- [桥接自检](experiments/reports/transfer/appworld-bridge-summary.json)用预设错解和正确步骤测试本地模拟 API 与官方评分。两组行为均由脚本指定，不计入迁移效果。
- 2026-12-28 起，W 回放冻结的 Weimates 记忆，W+P 另启 PEM，不提示检索。主指标为配对成功率差（W+P − W），另看改善、退化、模型调用数、Token 与耗时。[实验协议](docs/2026-12-25-procedural-experience-memory-design.md#23-运行顺序与数据隔离)。
- [W+P vs W 自检](experiments/reports/transfer/appworld-w-pair-check.json)通过。合成 W 快照、进程内模拟响应，验证两组输入相同、工具隔离、检索与官方评分。11 项离线单测通过，0 付费调用。未接入线上 Weimates，预设错解和正解不计收益。
- 2026-12-28 [W v1 插件自检](experiments/reports/transfer/appworld-w-plugin-v1.json)通过。两组共享同一筛选结果，系统消息各注入一次，只有 W+P 装载 PEM。12 项定向测试通过。进程内模拟响应，0 付费调用。当前使用 Weimates 字符估算回退，未测试在线更新或 Dream。此前的任务前缀自检仅作历史记录。
- 真实模型对照尚未开始。下一步在冻结选题时核对同源的脱敏 W 快照和 PEM 条目，估算成本后再决定是否执行。dev 内跨应用且难度至少 2 的独立场景共 5 个，未冻结选题。

## 版本与进度

2026-12-28 完成[目录迁移](README.md)。插件 33 项单测、11 项集成测试，实验 64 项测试和 10 项分页测试均通过。迁移后重新核对 E1 冻结批次、E2 召回与主动召回、E3 首步输入，并用进程内模拟响应验证 W+P vs W 桥接（`experiments/runs/appworld/aw-pair-20261228T025622959192Z/summary.json`）。0 付费调用。

- 正式插件 v0.4.2（见 `plugin/package.json`）。M1 手动经验存储与生命周期已实现；历史记录中 44 项插件测试通过，目录迁移后再次验证通过。
- 插件入口 `plugin/index.js`，检索 `retrieval.js`，结构 `schema.js`，生命周期 `lifecycle.js`，存储 `storage.js`；工具介绍 `plugin/docs/DETAIL.zh.md`。
- E3-01 分页任务基线、固定延迟与配对实验：`experiments/transfer/`，报告见 `experiments/reports/transfer/`，例如 `paired01-02-results.md`。
- E1-01 使用 Extraction v4，统一轨迹解析与证据 ID 校验已跑通；E1-02 已完成 Review v1/v2 对照，暂不继续调优，候选没有写入正式 PEM。

## 关键资料（优先按需读摘要）

| 文件 | 用途 |
|---|---|
| `experiments/reports/extraction/pilot04-review.md` | 批量提取质量 |
| `experiments/reports/extraction/pilot04-review-v2-analysis.md` | 审核对照和成本 |
| `experiments/reports/retrieval/transfer01-results.md` | 检索基线及指标定义 |
| `experiments/reports/retrieval/transfer01-threshold-idf.md` | 关键词阈值对照 |
| `experiments/reports/retrieval/transfer01-threshold-idf.json` | 30 组配置的结构化结果 |
| `experiments/runs/transfer01/` | 冻结计划、候选、排名和相关性评审（按需读取） |

- Git 默认忽略 `experiments/runs/`、`experiments/datasets/pilot01/index.json`、`experiments/datasets/pilot04/inputs/` 和 `experiments/datasets/appworld-data/`。原始轨迹在项目外，只读。换环境先检查工作树及哈希，缺数据时报告缺口。
