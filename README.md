# DSH 程序经验记忆（PEM）

PEM 研究 Agent 能否在新任务中复用过去的操作经验。项目在同一 Git 仓库中维护插件和实验。**DSH 加载目录是 `plugin/`**，开发和实验命令从仓库根目录运行。

查看[当前进度](STATUS.md)、[实验索引](EXPERIMENTS.md)、[长期决策](DECISIONS.md)和[交接说明](HANDOFF.md)。

## 目录

| 路径 | 内容 |
|---|---|
| [plugin/](plugin/) | 正式插件、工具、测试与[用户说明](plugin/docs/DETAIL.zh.md)。版本由 [package.json](plugin/package.json) 指定 |
| [experiments/extraction/](experiments/extraction/) | E1 轨迹提取、候选审核和提示词 |
| [experiments/retrieval/](experiments/retrieval/) | E2 关键词、语义、字段消融和主动召回 |
| [experiments/transfer/](experiments/transfer/) | E3 分页夹具、首步决策、AppWorld 配对与隔离自检 |
| [experiments/plugins/](experiments/plugins/) | W v1 与 AppWorld 实验插件，由配对脚本安装到隔离的 DSH_HOME |
| [experiments/common/](experiments/common/) | 共享路径、轨迹解析、DSH 启动与审计、实验配置 |
| [experiments/datasets/](experiments/datasets/) | 冻结样本与本地 AppWorld 数据 |
| [experiments/runs/](experiments/runs/) | 本地原始输出，分页工作区在 pagination/，AppWorld 会话在 appworld/ |
| [experiments/reports/](experiments/reports/) | 按 extraction、retrieval、transfer 分类的报告与指标 |
| [docs/](docs/) | [研究手册](docs/2026-12-25-procedural-experience-memory-design.md)与[阶段报告](docs/2026-12-25-pem-stage-report.md) |

当前 E3-04 主对照是 **W+P vs W**。两组回放同一份冻结的 Weimates 记忆，仅 W+P 可自主调用 PEM。模拟自检验证流程，真实任务的收益仍待评估。

### W v1 的输入与边界

[配对脚本](experiments/transfer/appworld_runner.py)的 `run_pair` 使用 `w_snapshot`，包含脱敏的 `profile` 和 `memory` 文本，可选 `soul`、正整数 `budget_tokens`。只传同一用户、同一工作区在目标任务之前的快照，保留 `source_id`。旧版 `w_context` 任务前缀已停用。

1. [冻结脚本](experiments/plugins/weimates-memory/freeze.py)通过当前 Python 环境只读导入同级 nanobot-http-service 的记忆筛选和预算函数。需要该源码和相应 Python 依赖。查询只取任务指令。默认预算 16,384 Token，缺少本地 cl100k_base 时记录 Weimates 字符估算模式。不同计数方式的结果分开报告。
2. 两组各自读取冻结结果。[W 插件](experiments/plugins/weimates-memory/index.js)校验 SHA-256 后注入 DSH 系统上下文。它不提供写入工具，不运行 Dream。W+P 额外加载原版 plugin/。两组都使用 [AppWorld 插件](experiments/plugins/appworld/)。
3. 用户任务不含 W 前缀。审计程序检查系统消息中的快照是否恰好出现一次，并核对工具和模型。仅供隔离实验，无需在 Desktop 安装这两个实验插件。

## 本地验证

从仓库根目录查询实验编号或运行离线测试。Python 脚本使用 `-m` 模块名，避免依赖当前脚本目录。

```bash
python3 -B -m experiments E3-04
npm --prefix plugin test
python3 -B -m unittest discover -s experiments -t .
python3 -B -m experiments.transfer.pem_m0 test
```

完整实验测试依赖本机的冻结输入和历史运行记录。语义编码使用 NumPy、macOS Swift 和本地中文向量。AppWorld 使用 `experiments/.venv/bin/python` 和 `experiments/datasets/appworld-data/`。这些本地资源不随 Git 完整分发。

已安装插件 peer 依赖时可用 `npm --prefix plugin run test:integration`。本机也可直接使用 DSH Desktop 自带的依赖运行集成测试，无需安装到插件目录。

```bash
ELECTRON_RUN_AS_NODE=1 "/Applications/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness" \
  --import ./experiments/common/desktop-peers.mjs plugin/integration/tools.test.js
```

检查插件分发清单可执行 `(cd plugin && npm pack --dry-run --offline --ignore-scripts)`。

## 迁移与复现

- 原 `pem-extract/` 的提取、召回、首步决策分别移入 E1、E2、E3。原 `pem-m0/` 的主动召回归 E2，分页夹具归 E3。原 `pem-exec/` 的通用执行器归 common，AppWorld 归 E3。
- 历史 JSON、会话内路径和输入哈希保留原值。迁移前的 DSH 会话仍记录当时的工作区。请保留原件，复测时使用新运行名和隔离工作区。
- `experiments/.env.local`、原始运行结果、私有数据和 `experiments/backups/` 只留在本机。真实模型调用、正式插件改动与正式库写入按 [项目约定](AGENTS.md) 单独确认。
