# 自主触发试验

## 当前 · AppWorld 批量近迁移试验

[入口](appworld_eval.py) · [任务对配置](config/appworld.json) · [回归测试](tests/test_appworld.py) · [AppWorld 官方说明](https://github.com/StonyBrookNLP/appworld/blob/main/README.md)。本机已安装，在项目根目录运行。正式 `plugin/` 与日常记忆库保持不变。

- **离线验证（0 付费）**：
  ```sh
  python3 -B -m unittest experiments.autonomous.tests.test_appworld experiments.autonomous.tests.test_evaluate -v
  python3 -B -m experiments.autonomous.appworld_eval --batch --split train --limit 10 --dry-run
  python3 -B -m experiments.autonomous.replay_extract
  ```
- **隔离机制变体（`--variant v071`，正式 `plugin/` 零改动）与阶段 2/3 归档**：
  - [variants/v071/](variants/v071/) 仅在实验副本中覆盖 `retrieval.js`、`autonomous/{policy,learn,index}.js`（12 槽去重里程碑证据 + `timeline`、同语种提取 + `ok=true` 拼写约束 + `maxTokens=4096` + 复合词 BM25、解除 64 工具中止、报错精排限 2 次 + 提取超时 60 s）。
  - 阶段 2（10 次真实提取回放，已完成，勿重跑）：[replay-v071-live-20261230T094020300086Z/report.md](runs/replay-v071-live-20261230T094020300086Z/report.md)。复现入口：`python3 -B -m experiments.autonomous.replay_extract --live`。
  - 阶段 3（同 10 对 `train` 端到端对照，已完成，勿重跑）：[v070 基线](runs/appworld-batch-live-20261230T083632482319Z/report.md) vs [v071 变体](runs/appworld-batch-live-20261230T094607895527Z/report.md)。扩批命令示例（由用户确认预算后执行）：
    ```sh
    python3 -B -m experiments.autonomous.appworld_eval --batch --split train --offset 10 --limit 20 --variant v071 --workers 2 --live
    ```
- **批量付费入口（由用户确认预算后执行）**：
  - 支持 `--split`：`train`（30 对）、`dev`（19 对）、`train_dev`（49 对）、`test_normal`（56 对）、`test_challenge`（139 对）、`all`（244 对）；均带本地官方 `world.evaluate()` 终态检查。
  - 支持 `--limit N`、`--offset M`、`--max-ref-calls K`、`--difficulty 1,2`、`--order stratified|id|calls`、`--workers W`（并发对数，默认 1）与 `--resume <batch_dir>`（断点续跑，已归档对不重发）。
  - 单批次产物统一写入 `runs/appworld-batch-{mock,live}-<时间戳>/`（`manifest.json`、`summary.json`、`report.md` 及 `pairs/<场景>/`）。
  ```sh
  # 示例：train 分层 10 对（2 并发）
  python3 -B -m experiments.autonomous.appworld_eval --batch --split train --limit 10 --workers 2 --live
  # 示例：train 全量 30 对（2 并发）
  python3 -B -m experiments.autonomous.appworld_eval --batch --split train --workers 2 --live
  # 示例：中断后续跑
  python3 -B -m experiments.autonomous.appworld_eval --resume experiments/autonomous/runs/appworld-batch-live-<时间戳> --workers 2 --live
  ```
- **评测外壳说明（不改正式插件 `plugin/`）**：
  - [appworld_worker.py](appworld_worker.py) 对运行期返回与 `api_docs` 文档的 `response_schemas` 同步脱敏（`password`→`account_ref`、`access_token`→`session_ref`、邮箱占位/文本→会话引用），保留 `parameters` 真实入参名，避免 AppWorld 83 份公开文档误触 `learn.js` 隐私正则导致 `skip=boundary`。
  - [appworld_eval.py](appworld_eval.py) 在实验隔离副本中隐藏 7 个显式 `experience_*` 工具，仅保留 `appworld` 与 PEM v0.7.0 自主钩子，消除模型首步自调 `experience_search` 引发的全员 `manual_memory_call`。
- **单对与批量预算参考**（以 `pilot` 真实运行 46 请求、37.8 万 Token 为基线，计入真实提取与精排按每对 50–65 请求、40–55 万 Token 估算；按 [DeepSeek Flash 未命中缓存价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) 参考上限估算，实测前缀缓存命中率约 90%，实际以第三方网关账单为准；每会话代理上限 30 请求，Token 与金额无硬上限）：
  - **10 对**：30 会话，约 500–650 请求，400–550 万 Token，未命中参考上限 ¥3.0–14.0。
  - **30 对（`train` 全量）**：90 会话，约 1,500–1,950 请求，1,200–1,650 万 Token，未命中参考上限 ¥9.0–42.0。
  - **49 对（`train_dev` 全量）**：147 会话，约 2,450–3,185 请求，1,960–2,695 万 Token，未命中参考上限 ¥14.7–68.6。
- 沿用 evaluate.py 三会话对照（每对 A → 冻结 → B_OFF / B_ON）、benchmark.py 原生 DSH 与计量代理。每臂单独 DSH_HOME、私有插件副本、独立 AppWorld 进程和数据库。汇总按可比配对统计 OFF vs ON 官方完全成功率、质量均值、胜负分布、效率差、按是否注入分组结果、记忆漏斗与单独列出的 A 学习成本，保留所有失败、零收益、未写入与异常。

### 仅新机器需要搭建

在仓库根目录使用 uv 和 Python 3.12。下列命令新建独立目录，已有环境请跳过。官方数据、依赖和运行证据均不提交。固定版本使用相对 APPWORLD_ROOT，避免含 memory 的绝对路径干扰数据库处理。设置 APPWORLD_CACHE 使安装器把测试文件放在项目内。

```sh
(
  set -e
  mkdir -p experiments/autonomous/runs
  mkdir experiments/autonomous/runs/appworld-setup-013
  cd experiments/autonomous/runs/appworld-setup-013
  export APPWORLD_ROOT=. APPWORLD_CACHE="$PWD/app-cache" UV_CACHE_DIR="$PWD/cache"
  uv venv --python 3.12 .venv
  uv pip install --python .venv/bin/python 'appworld==0.1.3.post1'
  uv pip freeze --python .venv/bin/python > requirements.lock
  .venv/bin/appworld install
  .venv/bin/appworld download data
)
```

## 文件任务回归 · 已完成首轮，不重复付费

[执行器](evaluate.py) · [第一组任务](config/eval.json) · [集成测试](tests/test_evaluate.py)。在仓库根目录运行，需 Python 3、Node、DSH 0.4.0-rc.1 和可用的本机回环端口。默认只连接本机模拟服务。

```sh
python3 -B -m experiments.autonomous.evaluate
```

下面是**付费入口**。经用户确认后由用户在 Mac 终端执行，读取项目 .env.local。每次执行都新建实验，不自动续跑。

```sh
python3 -B -m experiments.autonomous.evaluate --suite experiments/autonomous/config/eval.json --live
```

- 一组 7 个独立 DSH 会话。A 空库按默认机制自主提取，冻结工作区标识和实验库。顺序 B OFF/ON、C ON/OFF、D OFF/ON。各自新建 DSH_HOME，在同一路径重建初始文件。金标和其它任务不进入当前工作目录。旧快照不随测试写回；未建表即空库，未提取、没有 active、未召回、回答错误均继续。
- 两臂安装同一份正式 v0.7.0 的实验副本，仅重定向日志并记录检索候选与选中 ID。模型、可用工具、只读权限、查询和文件相同。OFF 空库，自动提取和召回都关；ON 使用冻结副本，任务前和报错后自动召回，关闭再提取。测的是已有记忆的增量，包括精排成本。插件工具声明的固定成本两侧相同，A 的学习成本单列。显式调用记忆工具的样本保留并标记对照失效。
- 任务文件为一个含 A、B、C、D 四个键的 JSON 对象，每项提供 query、files（相对文件名到内容）和 gold。只用可信合成任务，不向网关提交真实凭据。字符串精确匹配计 0 或 1 分。若 gold 为 [整数,行号列表]，总数和无重复行号集合各占 0.5，二者全对才成功。A 海岚及 B 林川按截止批次、复合业务键、整数修订和撤销规则计费；B 还需合并分账和排除跨期变化。C 查日程，D 镜湖改为撤销回退。未在真实模型上校准难度。
- 报告优先看 B，分别看 C 干扰与 D 退化。ON 减 OFF，质量正值更好，耗时、Token 和工具负值更省。三对合计仅描述本组。耗时取 DSH turn_start 至 turn_end，含召回，不含安装和进程启动。Token 取代理的所有实际请求，有缺失时保留已知小计，完整总数与对应差值为未知。重复错误按同一轮中相同工具、输入、报错正文的第 2 次起计数，仅覆盖宿主错误或显式非零退出。执行故障不算错误答案，报告计划数、可比数及异常。
- 检索动作、候选、选中、会话送达和主模型请求中的提示分开记录。会话与请求一致才判定注入。步骤和工具序列变化只作线索。经验质量、相关性、漏召回、实际采用及因果负迁移保留未知。可在 execute 的 judge 参数提供独立后处理，默认无模型评审。模拟服务按脚本返回动作和答案，不证明收益。
- 结果目录 runs/eval-{mock,live}-时间戳/。看 report.md、summary.json、tasks.json、frozen_workspace.json 和有表时的 frozen_pem.json。各会话下有 events.jsonl、proxy_calls.json、result.json、日志和隔离环境。保留所有失败，不将缺失数据当作零。模拟测试命令为 `python3 -B -m unittest experiments.autonomous.tests.test_evaluate`。
- 预算参考旧版原生计量中的同类文件任务。首组预计约 25–40 次请求（主任务、提取、精排合计），输入 12–22 万、输出含推理 1–3 万 Token。每会话代理最多转发 12 次，全组最多 84 次，触顶记异常。按 [DeepSeek Flash 官方未命中缓存价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)空闲输入/输出每百万 1/4 元、高峰 2/8 元，约 0.16–0.68 元。项目使用非官方网关，实际计费可能不同。Token 和金额非硬上限。

下文为暂停的研究及历史复现说明，不是当前待执行任务。

## 已暂停 · v0.8.0 离线原型

先看 [最新进度](../../STATUS.md#v080-current)、[设计与复现命令](v080/README.md) 和 [证据规则](v080/02-verification-and-lifecycle.md)。本机已有 [P1/P2 摘要](runs/v080-offline-20261230T063132202026Z/summary.json)、[旧版真实提取汇总](runs/baseline-v070-20261229T111329779879Z/live/summary.json) 与 [旧版诊断](runs/diag-v070-20261230/诊断报告.md)。这些 runs 文件未入库。下文付费命令仅供历史实验复现，不执行 P2 或历史语义试评。

| 入口 | 现状 |
|---|---|
| [capture.py](v080/capture.py) | P1 流式采集与本地触发。407 次冻结结果超出 386 次预算，385 次为事后探索，未选为默认值。 |
| [lifecycle.py](v080/lifecycle.py) | P2 旧提议保守重判及低层结算测试。 |
| [binding.py](v080/binding.py) | 从宿主任务和公开事件核对操作、验证、用户纠错与后台晋升。 |
| [replay.py](v080/replay.py) | P1/P2 历史回放。新增原引用、可见包、当轮完整事件的检查条件对照。 |
| [regression.py](v080/regression.py) | 隔离合成与命令行验证，留存逐例输入、结果、异常及可选历史对照。 |

### 当前结论与下一步

[第二轮复核和执行命令](v080/README.md#7-p2-第二轮独立复核与事件回归) · [最新结果](runs/v080-p2-20261230T070213697654Z/summary.json)。32 项测试通过。193 个场景中 25 条应激活全部通过，含 15 条 observe 后续晋升。9 次用户否定准确停用，75 次歧义或证据不足正确弃权。旧 190 条提议仍无 active。两组采用不同输入协议，不直接比较激活率。

当前已冻结 P2，先按[真实轨迹机制可行性研究方案](v080/README.md#feasibility)区分高价值机会、结果可得性与流程遗漏。正式 160 轮已预留，另有 23 份试评材料已准备。尚未执行语义评审。暂不调用付费模型，不开展 P3。历史合成回归命令为 `python3 -B -m experiments.autonomous.v080.regression`。

### 真实轨迹小规模试评（已准备，未调用）

[准备脚本](review_pilot.py) · [学习价值提示](config/review_value.zh.txt) · [独立证据提示](config/review_evidence.zh.txt) · [本机摘要](runs/review-pilot-20261230T072554895886Z/summary.json) · [结构对照](runs/review-pilot-20261230T072554895886Z/comparison.json)。P2 冻结文件不变。本轮问题是两遍评审能否分清值得学、独立证据可得以及输入包遗漏。遇到无法定位的引用、盲评泄漏或材料缺口先记录未知，不能据此调整晋升阈值。

- **隔离**。按方案 v1 的 14 层配额先固定正式 160 轮，隔离其 74 个源会话。剩余会话中 agent-traces 仅 4 个，各按固定散列取一轮。pi-web 按未触发超长、预算、其它、边界、异常、skip、提议的顺序，各取 2、2、1、2、3、5、7 个不同会话。26 轮名单与正式样本的会话交集为 0。先取样后检查隐私，2 轮旧边界和 1 轮冻结阻断只保留本地统计，不替补。23 份本地材料含 pi-web 19、agent-traces 4；按旧路径分为提议 9、skip 6、请求或响应异常 3、未触发 5。仅用于试评流程，不可按比例外推。
- **材料**。逐例核对原始文件及规范化轮次哈希、调用/结果配对、状态、可见引用及截断。保留原有分支和必要的上一请求，检查未来轮次数量，不展示后续内容。local_only 下仅保存经过自动遮蔽的本地材料，仍可能含项目代码、路径等敏感信息，不能视作已获外发许可。无联网提交通道。split.json、audit.jsonl、comparison.json 和 anomalies.json 与评审输入隔离。
- **评审顺序**。每例先用 value 隐藏工具结果和助手答复，锁定可迁移条件、动作差异、增量、分数和可证伪检查。再由 bind_claims 只转交 ID、类型、主张、引用和检验标准，绑定 evidence 的空模板。另开无对话历史的请求审查公开结果。第一遍漏掉的失败事实或纯文本经验单列，不回填初评分。两遍分工不构成独立双标。完成后本地按 rN 与旧包和冻结投影比对，核验引文及同目标关联。缺引用、截断或无效回复保留原失败，不默认重试。
- **当前结构结果**。23 轮共 441 对工具事件，其中 8 对为隐式状态。18 轮有旧请求包，合计 202 个可投影事件。旧包保留 81 个，其中 29 个截断；冻结 v0.8 投影保留 115 个，其中 55 个截断。仅说明可见性，不能据事件数判断遗漏了关键证据。只有 2 轮有同分支可见后续轮次，主要评 T0，不估计延迟确认率。试评不含新提取、任务重跑、未来反馈或反事实补片段调用。
- **成本**。用同一模型的 378 份已记账输入拟合字符类别与输入 Token 的关系，按会话分 5 折，历史绝对百分比误差中位 2.96%，P90 7.05%。历史最长 7,466 Token，试评 12 轮超出该范围，其中 6 轮超过 32k，最长约 11.69 万，误差不可直接外推。实际提交前必须核实网关的上下文限制及数据授权，不静默截断。A、B 预计输入各 65,891 和 476,622 Token，尚未计入 A 转交的主张。以下均按 46 次、零缓存、无重试，输出含推理。常规假设每次 1,800 输出，相比旧提取输出中位 1,051.5 留有余量。压力情景不构成费用上限。

| 情景 | 每轮转交 / 每次输出 | 输入 Token | 输出 Token | 总 Token | 空闲 / 高峰参考价（元） |
|---|---|---:|---:|---:|---:|
| 精简 | 200 / 900 | 547,113 | 41,400 | 588,513 | 0.71 / 1.43 |
| 常规 | 500 / 1,800 | 554,013 | 82,800 | 636,813 | 0.89 / 1.77 |
| 压力，基础输入另加 30% | 1,500 / 4,096 | 739,767 | 188,416 | 928,183 | 1.49 / 2.99 |

参考 [DeepSeek 官方 Flash 价目](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)，每百万输入未命中缓存空闲 1 元、高峰 2 元，输出分别 4 元、8 元。项目网关 DeepSeek-V4.1-Flash 的实际版本、计费和限额未确认。未发起请求，实耗 0。复现需本机冻结数据、Python 和 NumPy，在仓库根目录执行下列离线命令。每次准备新建独立 runs 目录。

```sh
python3 -B -m unittest experiments.autonomous.tests.test_review_pilot
python3 -B -m experiments.autonomous.review_pilot
```

## v0.7.0 有无 PEM 插件耗时与 Token 基准（benchmark.py）

对比 **完全未安装 PEM（`NO_PLUGIN`）** 与 **安装 PEM v0.7.0 默认配置（`PEM_COLD` 空库 / `PEM_WARM` 冻结学习库，可选 `PEM_OFF` 仅装插件不开自动钩子）** 在同一任务上的耗时、Token、步数与正确率。

- **流量计量**：通过本机透明流式代理 `MeteringProxy` 拆分每次请求的主 Agent（含 7 个 `experience_*` 工具 Schema 字节数与首步 Prompt）、`pem-rerank`、`pem-extraction` 的精确耗时与 Token（含缓存命中/未命中与推理 Token）；同时按 `dsh headless --json` 事件时间戳拆出 `startup_ms`、`pre_step1_ms`、`answer_ms`（主回答完成前）、`turn_stopping_ms`（收尾提取阻塞）和 `turn_wall_ms` / `process_wall_ms`。
- **任务与隔离**：2 个时间隔离的学习任务（`L1_learn` 多版本配置核对、`L2_learn` 严格模式校验脚本避坑）自主生成冻结 `frozen_pem.json`，4 个评测任务涵盖纯开销场景（`E1_lookup` 单次查询测节费跳过、`E2_unrelated` 无关多文件测收尾提取与精排误触发）和程序迁移场景（`E3_config_audit`、`E4_cli_pitfall`，不同目录/脚本/数据，避免泄漏）。各组采用 ABBA 交叉顺序并支持 `--resume` 断点续跑。
- **离线验证（0 付费调用）**：
  - 纯单元测试：`python3 -B -m unittest experiments.autonomous.tests.test_benchmark.TestBenchmarkUnit -v`
  - 真实 DSH 0.4.0-rc.1 + 本地模拟服务全链路验证：`python3 -B -m unittest experiments.autonomous.tests.test_benchmark -v`
- **真实模型实验（需确认费用后执行）**：
  - 推荐（每题 2 轮交叉重复，共 22 个独立会话）：`python3 -B -m experiments.autonomous.benchmark --live --repeats 2`
  - 最小试跑（每题 1 轮，共 12 个独立会话）：`python3 -B -m experiments.autonomous.benchmark --live --repeats 1`
  - 产物落在 `runs/perf-live-<时间戳>/`（`summary.json`、`report.md` 及每例 `events.jsonl`、`proxy_calls.json`）。

## v0.7.0 冻结提取基线

当前计划仅对应本机 runs/baseline-v070-20261229T111329779879Z，依赖未提交的源文件和冻结索引。保留 P01 的 138 份文件哈希、585 轮和 386 个触发点。冻结副本来自 d822c5d。仅评估提取侧，关闭自动召回和精排，保持触发、限频、Top-3 已有经验、校验和写库逻辑。每个源会话起始为空库，按父链传递，分支共享前缀复用快照。不得将结果当作跨会话记忆演化、实时 DSH 或真实任务收益。时间衰减使用实验运行时间。

首批预选 4 个无分支会话各前 2 次触发，包含两数据来源、工具/纯文本/跟进，不代表全部轨迹。主查请求是否按计划触发，模型决定与实际落库是否一致，证据是否有效，是否泄漏具体答案，Token 和延迟是否可接受。若出现漂移、接口失败、错误写库或敏感输出，应保留证据并暂停扩批。模型 skip 是有效结果。

仓库根目录运行 `python3 -B -m experiments.autonomous.baseline --live --limit 8` 发起最多 8 次真实请求。执行前确认项目 .env.local 指定的网关可接收脱敏后的历史材料。使用项目配置的 Chat Completions 接口，禁止自动重定向，未做自动重试。真实批次和 prepare、offline、mock-* 目录分开，后者只有模拟回复。检查 live/summary.json，每个源哈希和节点目录保留脱敏输入、公开回复、用量与写库快照。默认 8 次，扩批需另作决定。

单条断连、超时、HTTP 错误、截断及无效响应会单独归档，沿用上一步经验库快照继续。续跑复用已归档结果，失败项也不重发。completed 包含失败项，模型主动 skip 单独统计。用量缺失计入 missing_usage，不能按零费用处理。输入哈希不符、无法判定状态的未完成记录、运行环境或落盘故障仍会停止批次。


## v0.7.0 自主触发对照与轨迹回放

在仓库根目录使用 Python 3、Node 和固定 DSH 0.4.0-rc.1。均无付费模型调用。

- `python3 -B -m unittest experiments.autonomous.tests.test_trace_batch` 验证消息分片、分支、配对和中断处理。
- `python3 -B -m unittest experiments.autonomous.tests.test_autonomy_control` 用本机回环服务和隔离的真实 CLI 对相同任务分别关闭或开启提取、召回，核查请求、存储与送达。结果在 runs/host-control-*/。
- `python3 -B -m experiments.autonomous.trace_batch` 只读相邻的 weimates智能体记忆/记忆评估集/任务记忆 下的 pi-web/_upload_staging 和 agent-traces/sessions。只按父链重建已完成的公开事件，使用正式插件注册的监听器。对比全部关闭、默认和 conserve=false。空库、模拟提取固定返回 skip。输出 runs/p01-*/summary.json、manifest.json、anomalies.json 及 turns.jsonl。用 source 哈希和 node 结束行定位。共享前缀只计一次，分支独立重建预算。pre 和 errorSearch 指进入召回时读取记忆表，requests 是提取请求数，不是经验条数。

下方旧收益实验保留为历史记录，不用来判断 v0.7.0 的收益。

用户只提供任务。验证学习任务中的操作能否触发提取，以及后续任务能否检索、采用经验并改善结果。

## v0.6.1 跨任务收益实验

从仓库根目录执行 `python3 -B -m experiments.autonomous.benefit --live`。使用项目根目录 .env.local，Python 需支持 compression.zstd 或已安装 zstandard。结果在 runs/benefit-live-*/summary.json。配置与输入指纹、评分和顺序见 [benefit.py](benefit.py)。本机回归使用 `python3 -B -m unittest experiments.autonomous.tests.test_benefit`。旧试验原始文件存在时可运行 `python3 -B -m experiments.autonomous.replay_fix` 对比原版和现版的证据及召回，不发模型请求。

### 预先确定的问题和判定

过去单题两组都答对。这次检验同类任务中，具体经验能否比无提示和一般提醒多做对题，并检查遇到相反口径时是否退化。单个学习来源、每题每组只跑一次，固定任务族与相似问法只适合判断下一步方向。即使全通过也无法证明普遍收益。

- A 沿用北仓学习任务，要求说明方法和复核。数字不对、无可自动参考经验或发生异常就停止。仅 A 允许提取一次。将实际生成的经验冻结，不手改、不补录、不回填答案。
- T1–T4 分别改变修订号位数与行序、分组单位、历史截止点、负数和零。T5–T6 要求撤销后回退到有效版本，旧方法会算错。所有组都能读取当前口径。教室题仅离线做误召回检查。四道同规则题全未命中时停止省费，部分漏召回的题仍纳入主对照。
- 每题由 OFF、GENERAL、PEM 各跑一次。OFF 空库关闭自动提示。后两组用同一份候选、同一检索判断和注入位置，GENERAL 在隔离副本中仅替换已触发的提示正文。一般提醒不提供库存方法，长度未配平，成本差异单列。没有命中时两个组均不提示。六种执行顺序各用一次，每次新建 DSH_HOME，不复制对话。相同题目的用户输入、文件和工具相同。
- 主指标为总数与入选行号同时正确。行号顺序不限，重复、遗漏、额外行或未按 JSON 数组输出均判错。四道同规则题分别对比 PEM 与两个对照的独赢、独输，另看两道例外题。若同规则题相对两组均净改善且例外题没有新增退化，再考虑扩样验证。若仅优于 OFF，先看通用提醒；若都答对，记为无法区分；若送达后退化，检查是否违反本地口径。工具行为和送达记录单独复核，不能推断内部采纳。
- 主任务步骤、工具次数、Token、提取用量及耗时留在 summary.json。events.jsonl、DSH 会话、输入快照和日志按组保留。发生异常看原始记录，禁止将未完成试验当作完整比较。约 27 万仅为预估，非硬限制。

## 原生插件验证

从仓库根目录执行 `python3 -B -m unittest experiments.autonomous.tests.test_plugin`。测试将 [PEM](../../plugin/docs/DETAIL.zh.md) 离线安装到独立的 DSH_HOME。Python 只准备工作区和本地模拟模型，提交原始任务并核对请求、存储和跨工作区隔离。插件独立完成提取、召回与注入。结果在 `runs/plugin-*/summary.json`。需要本机回环端口和 DSH 0.4.0-rc.1。

## v0.6.0 原生四任务真实试验

仓库根目录执行 `python3 -B -m experiments.autonomous.native_pilot --live`。使用项目根目录 .env.local 和 DSH 0.4.0-rc.1。每次生成 runs/native-live-时间戳/summary.json，每题独立 DSH_HOME，插件副本只把诊断日志改送标准错误。离线回归入口为 `python3 -B -m unittest experiments.autonomous.tests.test_native_pilot`。

A 要求说明库存核算方法、依据和复核结果，不提醒记忆。普通成功读取可能跳过。没有符合自动参考条件的候选时以 stopped:A 结束。只有 A 允许自动提取，最多一次。后续三题禁用学习。B_OFF 空库并关闭自动召回，B_ON 和无关题 C 分别复制 A 的冻结库。对照保留相同工具、工作区标识和 B 输入。发现显式记忆工具调用、测试库变化或插件报错时停止，保留证据。

A 仅按末行数字评分，B、C 比较完整答案。核查会话中的 pem-recall 来源、调用顺序、答案和耗时。主任务步骤与提取用量分列。送达不代表采纳，A 的方法和复核要求也使本试验不能估计自然触发率。单题固定顺序仅供诊断。

## 早期 Python 原型

以下流程用于保留原型对照。它使用独立的候选 JSON 文件和外部调度，不能用来判断已安装的插件是否生效。日常使用插件无需启动该原型。

### 目录

| 文件 | 职责 |
|---|---|
| [loop.py](loop.py) | 执行独立任务、监听工具事件、调度提取、附加经验并保存结果 |
| [extraction.py](extraction.py) 和 [config/](config/) | 脱敏、证据校验、提取提示词与 DSH 工具限制 |
| [rank.mjs](rank.mjs) | 复用 PEM 关键词排序，选择至多一条经验 |
| [runtime.py](runtime.py) | 校验 CLI 版本并隔离 DSH_HOME |
| [pilot.py](pilot.py) | 四任务对照和可复现的合成输入 |
| [tests/](tests/) | 离线测试和本地模拟服务 |
| `runs/<运行名>/` | 本次输入、独立会话、轨迹、候选、输出与对照摘要。仅保存在本机。 |

## 触发条件

1. 任务开始时读取同一实验工作区此前发布的候选。关键词需同时命中 `when` 和另一字段。将选中经验作为未审核的参考资料附加到请求，要求模型核实前提、例外和检查项。正式插件仍只检索审核后的观察期经验。
2. 按工具调用 ID 配对证据。报错后首次出现非空成功结果、且无待返回调用时，异步提取当时的轨迹。先后发生不代表错误已解决。其余任务在正常结束且有成功工具结果时提取。每题最多一次，早触发后不补提后续步骤。
3. 提取输入只含原请求和脱敏工具证据。超过 40,000 字符时记录异常，不提交。候选须通过结构和引用校验，至少引用一次成功结果，并通过长度与脱敏检查。任务正常结束后才向后续任务发布。成功返回不能证明任务正确。

## 离线验证

从仓库根目录运行。需要 Python 3.10+、Node.js、DSH 0.4.0-rc.1 和本机回环端口。默认读取 macOS 已安装的 DeepSeek Harness。其他安装位置可用 `PEM_DSH_BIN` 指定同版本 CLI 的绝对路径。

```sh
python3 -B -m unittest discover -s experiments/autonomous/tests -v
```

模拟模型按脚本回复。测试检查真实请求、工具动作、无关任务、关闭记忆、证据错误、中断和工作区隔离。复核时从 [当前进度](../../STATUS.md) 找到对应运行名。

## Python 原型的付费试验

以下命令调用付费模型。仅在确认费用后使用。配置从仓库根目录未提交的 `.env.local` 读取，需设置 DEEPSEEK_MODEL、DEEPSEEK_BASE_URL 和 DEEPSEEK_API_KEY。只使用允许提交给模型的非敏感文件。只读模式和文本脱敏不能保证数据完全隔离。

```sh
python3 -B -m experiments.autonomous.pilot --live
```

程序在 `runs/live-时间戳/` 新建一次对照。A 核算北仓库存并学习。B 用同一份南仓数据，依次关闭和开启经验。C 查询教室，检查误触发。仅 A 可以提取，无候选或流程异常即停，不自动重试。最多四个任务会话和一次提取，任务会话可能多次调用模型。

单独试验可先在 `runs/demo/work/` 放入测试文件，再连续提交任务，每次使用新会话。同一运行名仅供同一用户和项目使用，不要复用模拟测试目录。

```sh
python3 -B -m experiments.autonomous.loop --live demo '核对当前目录的库存记录'
```

## 读结果

先看运行目录下的 `summary.json`（四任务对照），再看 `tasks/<时间>/` 内的文件。

- `summary.json` 记录触发时机、候选数量、附加 ID、用量、耗时和错误。
- `evidence.json`、`extract/checked.json` 和 `published.json` 说明提取依据及发布结果。
- `match.json` 记录选中项。结合 `trace.json` 和 `task/response.json` 检查实际操作与答案。

漏触发或误送先查条件。已送达但无行为变化时，检查经验是否适用和可执行。比较关闭与开启时的正确性、工具次数和读取顺序。单题固定顺序不足以证明普遍收益。

### 冻结首批续跑

原始 plan.json 和 before-resume/ 保持原样。plan-resume.json 单独固定续跑脚本，模型、样本、插件和参数不变。已保存的 length 响应按 truncated 计入用量，既不重试也不补全 JSON。超过原生 30 秒窗口的回复记 deadline。两种结果均不产生库变动，批次继续运行，结束可显示 complete_with_anomalies。没有完整响应的未知中断仍停止并保留记录。completed 统计已归档的尝试，需结合 decisions、written、anomalies 判断实际产出。

### 累计 50 次的扩批

在仓库根目录运行 `python3 -B -m experiments.autonomous.baseline --live --limit 50`。保留首批 8 个实测结果，新增最多 42 次。原 386 个触发点按来源分组，各组内部沿用冻结顺序，各取 21 个新点且单会话最多新增 3 个。仅按来源与位置选取，不按模型答案挑选。50 个点涉及 23 个会话，两个数据源各 25 个；这是一组分层样本，不能直接估计原始数据源混合分布的总体比例。执行器和选择清单固定在 plan-50.json，扩批前的执行器和 8 次摘要留在 before-50/。保留首批失败和费用，不重试。汇总看 live/summary.json 及 live/comparison-50.json 中的 pilot、added 和分来源指标。仍以截断、拒绝、实际写库和带入已有经验的比例判断问题；没有已有经验时不能评价合并或替换能力。
