# PEM 实验索引

用 **方向编号-实验序号 + 中文名称** 查找实验。例如 E2-01 是经验召回方向的第一个实验。编号固定，模型版本、对照组和运行次数另记。当前进度见 [STATUS.md](STATUS.md)。

| 编号 | 名称 | 旧称 | 脚本 | 报告 |
|---|---|---|---|---|
| E1-01 | 轨迹经验提取 | Pilot01、Pilot02、Pilot03、Pilot04、Extraction v4 | [pilot.py](experiments/extraction/pilot.py) [batch_v4.py](experiments/extraction/batch_v4.py) | [提取评审](experiments/reports/extraction/pilot04-review.md) |
| E1-02 | 候选经验审核 | Review v1、Review v2 | [review_v1.py](experiments/extraction/review_v1.py) [review_replay.py](experiments/extraction/review_replay.py) [review_v2.py](experiments/extraction/review_v2.py) | [v1](experiments/reports/extraction/pilot04-review-v1-analysis.md) [v2](experiments/reports/extraction/pilot04-review-v2-analysis.md) |
| E2-01 | 关键词召回基线 | Transfer01 | [transfer01.py](experiments/retrieval/transfer01.py) [transfer_eval.py](experiments/retrieval/transfer_eval.py) | [召回结果](experiments/reports/retrieval/transfer01-results.md) |
| E2-02 | 阈值与 IDF 对照 | Threshold、IDF | [retrieval_trial.py](experiments/retrieval/retrieval_trial.py) | [阈值对照](experiments/reports/retrieval/transfer01-threshold-idf.md) |
| E2-03 | 语义与混合召回 | Semantic01 | [semantic_trial.py](experiments/retrieval/semantic_trial.py) | [结果](STATUS.md#e2-03-语义与混合召回) |
| E2-04 | 检索字段消融 | Fields01 | [field_trial.py](experiments/retrieval/field_trial.py) | [结果](STATUS.md#e2-04-检索字段消融) |
| E2-05 | 独立召回样本筛选 | Transfer02 | [transfer02_inventory.py](experiments/retrieval/transfer02_inventory.py) [transfer02_screen.py](experiments/retrieval/transfer02_screen.py) [transfer02_review.py](experiments/retrieval/transfer02_review.py) | [初筛](STATUS.md#e2-05-独立召回样本筛选) |
| E2-06 | 主动召回 | Natural01 | [natural01.py](experiments/retrieval/natural01.py) [natural_audit.py](experiments/retrieval/natural_audit.py) | [方案](experiments/reports/retrieval/natural01.md) [无记忆基线](experiments/reports/retrieval/natural01_A/review.md) |
| E3-01 | 分页任务近迁移 | M0、page_01、paired01、paired02、delay | [pem_m0.py](experiments/transfer/pem_m0.py) | [基线](experiments/reports/transfer/page_01-baseline.md) [配对](experiments/reports/transfer/page_01-paired.md) [首轮](experiments/reports/transfer/paired01-results.md) [两轮](experiments/reports/transfer/paired01-02-results.md) [延迟](experiments/reports/transfer/page_01-delay.md) |
| E3-02 | 首步决策迁移 | Decision01 | [decision_inventory.py](experiments/transfer/decision_inventory.py) [decision01.py](experiments/transfer/decision01.py) | [方案](experiments/reports/transfer/decision01-plan.md) [结果](experiments/reports/transfer/decision01-results.json) |
| E3-03 | 关键决策点迁移 | Decision02 | — | [草案，已跳过](docs/2026-12-25-procedural-experience-memory-design.md#27-e3-03-关键决策点迁移) |
| E3-04 | AppWorld 完整任务迁移 | AppWorld、Phase 0 | [appworld_runner.py](experiments/transfer/appworld_runner.py) [verify_phase0.py](experiments/transfer/verify_phase0.py) [verify_appworld_bridge.py](experiments/transfer/verify_appworld_bridge.py) | [隔离自检](experiments/reports/transfer/phase0-summary.json) [历史 A/P 自检](experiments/reports/transfer/appworld-bridge-summary.json) [前缀自检](experiments/reports/transfer/appworld-w-pair-check.json) [W v1 插件自检](experiments/reports/transfer/appworld-w-plugin-v1.json) |

## 三个方向分别回答什么

- **E1 经验提取**：从过去的执行中学到了什么？E1-01 由脚本触发，尚未验证 Agent 自行决定何时学习。
- **E2 经验召回**：需要时能否找回合适的经验？E2-01 至 E2-04 测检索算法，E2-05 只做样本筛选，E2-06 测主动检索，目前仅完成无记忆组。
- **E3 经验迁移**：找到经验后能否改善新任务？E3-01 明确提示检索，E3-02 直接提供经验，E3-04 主对照为 **W+P vs W**，同一份 Weimates 记忆下只改变 PEM 是否可用。仅完成模拟自检，见[实验协议](docs/2026-12-25-procedural-experience-memory-design.md#23-运行顺序与数据隔离)。

## 查找方法

在项目根目录运行 `python3 -B -m experiments` 查看目录。可追加方向、编号、旧称或脚本名，例如 `python3 -B -m experiments Transfer01`。只查询索引，不执行实验。

脚本和报告已迁移到 experiments/，存储键、提示词和原始 JSON 内容保留。A、C、P 是各实验内的对照条件，M0、M1 也是历史开发里程碑，具体含义以原协议为准。新增实验在对应方向内顺延编号，复测沿用原编号。
