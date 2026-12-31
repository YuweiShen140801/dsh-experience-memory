# PEM 当前进度 · 2026-12-31

## 当前 · 正式插件 v0.9.1 宏观 workflow 解除条数上限与受控翻页（离线全通，下次重载生效）

按用户要求取消宏观 `workflow` 提取的条数上限，升级正式插件至 **`v0.9.1`**（不中断当前 Desktop 中正在运行的 `v0.9.0` 会话 `session-28f3c5d7`，下次重载 Desktop 生效）：
- 解除提示词 `0–2 条` 限制，改为按证据独立性提取零到多条 `workflow` 并支持 `more: true` 受控翻页（仅当本页新增有效条且 `more: true` 时续翻，空页/重复页即停）；
- `learnMacro` 传入的已有 `workflow`（`existing`）取消 5 条硬上限，改为按 4,000 字符预算按最近更新优先带入，避免工作流增多后漏合并。
- 回归结果（0 付费）：单元测试 **30/30**、集成测试 **30/30**（新增多页宏观提取 + 重复页终止测试）、原生 DSH 0.4.0-rc.1 模拟测试 **16 项全通**（[summary.json](experiments/autonomous/runs/plugin-v091-8otsrauj/summary.json)，耗时 17.0 s）。

- **`v0.9.0` Desktop 真机热库试跑记录**（`session-28f3c5d7-2dc3-43bc-b17c-d132e619c13e`，工作区 `3608afe4-...`，保留 `49b5ec57` 产生的 8 条经验起跑，跑至 T1 S32 手动停止）：
  - T1 S1 `pre_task` 首次真机触发无上限多选召回：BM25 命中 5 候选 -> `pem-rerank`（4.9 s、1,677 Token、`finishKind: "stop"`）同时注入 2 条经验（`a8e8b7d0-...` ZIP 脚本解码与免 heredoc、`3488121d-...` 批量文本提取，共 876 字符）。
  - **首轮 `llm_retries = 0`**（此前 3 次空库首轮均在第 5 步 `python3 - ` 截断失败并触发 5–15 次重试），T1 S4 直接用 `python3 -c` 解码 ZIP 并顺畅推进 32 步 / 33 次工具调用。
  - T1 S24 首次真机触发 `macro_extract_trigger`（24 安全工具、4 大纲、21 阶段），`pem-macro-extraction` 成功（45.5 s、9,164 Token、`finishKind: "stop"`），实时写入 **2 条 `active` 项目级 `workflow`**（`投标文件编制前置归位与解析流程`、`投标编制证据分层标注与用户决策闸门`）；T1 S9/S18 对 2 条既有策略完成 `merge` 升级。目前投标工作区共 **13 条经验（8 `active` 含 2 `workflow` + 5 `observe`）**，全程 0 报错。

## 归档 · 正式插件 v0.9.0 双层提取 + 上下文预算无上限召回已落地（Desktop 已加载运行）

经用户确认，已将四项完全通用（零任务硬编码）的实证升级合入正式插件 `plugin/`（**v0.9.0**），未改动正式记忆库 `~/.dsh/storages/pem.json`：
1. **DSH 失败尾标识别**（[learn.js](plugin/autonomous/learn.js)）：`observe()` 在截断前检测 `[exit code: <非0>]`、`[killed by signal: ...]`、`[timed out...]`、`[status: failed|error]` 并保留错误尾部，解决 `bash` 非零退出仍报 `isError=false` 导致的 `pitfall` 误拒与 `on_error` 失灵。
2. **微观 + 宏观 `workflow` 双层提取**（新增 [macro.js](plugin/autonomous/macro.js)）：同会话同工作区跨轮维护脱敏宏观骨架（技能/规范文档结构大纲、相对目录与产物拓扑、压缩阶段里程碑），前轮报错中断不丢安全大纲与已执行阶段；在每 24 次安全工具里程碑或轮末触发宏观 `workflow` 提取（默认 `maxTokens=8192`、90 s 限时、兼容字符串数组 `when` 规范化）。
3. **取消召回条数上限，改为上下文字符预算保护**（[recall.js](plugin/autonomous/recall.js)、[index.js](plugin/autonomous/index.js)）：BM25 扩大至 20 候选 + 语义精排多选 `{"selected":["id1","id2",...]}`（兼容旧单选格式）；按 `workflow` 优先装入上下文预算（默认 `pre_task` 6,000 字符、单次 `on_error` 3,000 字符、单轮总召回 12,000 字符）；取消整轮仅限 1 次报错注入与默认 2 次报错精排上限，保留同类报错与已注入 ID 去重。
4. **脱敏诊断增强**：`pem-diagnostics.jsonl` 新增 `macro_extract_trigger`/`macro_extract_skip`、多条 `itemIds`/`injectedCount`/`budgetTrimmedCount`/`injectedChars` 与 `skipped_context_budget`。

离线回归全通（0 付费）：
- 单元测试 **30/30**（`npm --prefix plugin test`，含新增 [macro.test.js](plugin/test/macro.test.js)）。
- 集成测试 **29/29**（[tools.test.js](plugin/integration/tools.test.js)，覆盖 DSH 失败尾标、跨轮宏观 `workflow` 提取、多条 `workflow` 优先预算召回与多报错召回）。
- 原生 DSH 0.4.0-rc.1 模拟测试（[summary.json](experiments/autonomous/runs/plugin-v090-phffnl8n/summary.json)）：**16 项全通**（含多条 `pre_task` 召回、脱敏诊断与 0 字节损坏库回归，耗时 16.3 s，付费 0）。

下一步：等待用户重新加载 DSH Desktop 确认 `version: "0.9.0"` 启动正常，再决定 B/C 对照实验起跑方式。

## 归档 · 正式插件 v0.8.3 真机 Desktop 自主提取与持久化首通（2026-12-31）

已备份并移出损坏的 0 字节 `~/.dsh/storages/pem.json`（备份为 `pem.json.empty.bak`），DSH Desktop 重新加载 PEM `v0.8.3` 成功（`storageReady: true`、`autonomyInstalled: true`）。

在隔离的 `dsh-experience-memory` 工作区（`workspaceId = 4a1421e1-f5ab-4c02-a9ef-cf127fe974ec`，不污染 `1、投标助手` 工作区）完成 1 轮真机提取烟雾验证（`session-1fd08dab-8e0f-4940-a720-140eb4d86e24`，`pem-gateway / DeepSeek-V4.1-Flash`）：
- 全链路首次真机跑通并自动生成 `~/.dsh/storages/pem.json`（2,971 字节，写入 1 条 `active` / `tool_method` 经验 `e51c3aaf-b436-4292-b822-81a15298733d`，含中英文 `retrieval` 各 3 项，无具体版本号/路径/隐私泄漏）。
- `~/.dsh/logs/pem-diagnostics.jsonl` 完整记录了 9 条事件：第 1 步命中 2 次敏感工具隔离（`isolate` epoch 1→2）与中段 `single_lookup` 跳过后，后续安全工具继续提取；`pem-extraction` 耗时 14,304 ms、4,409 Token（输入 2,809、输出 1,600）、`finishKind: "stop"`、`ok: true`、`persist ok: true`。
- 已完成第 2 轮真机新建会话召回烟雾验证（`session-f9e1794d-d380-4945-91e5-2134e523eea0`，同工作区 `4a1421e1-...`，`1、投标助手` 仍为 0 条）：
  - `pre_task` BM25 命中 1 条候选 -> `pem-rerank` 成功选中（`ok: true`、2,743 ms、428 Token、`finishKind: "stop"`）-> 成功注入 `[PEM参考|...]` 且主请求未触发 `guardrail_violation`，`stats.hits` 递增为 `1`；
  - 轮中第 4 步、第 8 步自动触发两次 `mid_turn` 分段提取（分别 13.8 s / 5,545 Token 与 18.8 s / 6,046 Token），第 4 步因 `invalid_refs` 被拦截并留痕，第 8 步 `merge` 生效并将 `e51c3aaf-...` 实时更新至 `version 2`；第 9 步 `turn_end`（9.5 s / 4,132 Token）模型返回 `model_skip`。
  - 至此，PEM `v0.8.3` 在 DSH Desktop + `pem-gateway / DeepSeek-V4.1-Flash` 下的**启动、隔离、分段提取、合并落盘、跨会话召回、精排、注入与命中统计**全链路均已真机跑通。

- 投标助手 B 组完整阶段归档（[summary.json](experiments/autonomous/runs/bid-v083-49b5ec57/summary.json)，`session-49b5ec57-0b98-4f35-b6b9-39d3ae4251a8`，工作区 `3608afe4-...`，T1 S5 截断报错 + T2 人工辅助跑至 S68 手动停止）：
  - 总计 75 主步、114 次工具调用（`bash` 60、`read` 35、`glob` 5、`write` 5、`apply_patch` 5 等），主任务总计 7,996,800 Token（未命中输入 135,079 / 缓存 7,831,296 / 输出 30,425）。
  - PEM `v0.8.3` 发起 **18 次 `pem-extraction`（18/18 `ok`、`0` 报错）**，累计 106,431 Token（占主任务 1.3%）、同步阻塞 368.1 秒；实时落盘 **8 条经验**（6 `active` + 2 `observe`，0 条项目级 `workflow`，8/8 均为工具/环境/数据处理实操技巧），触发 4 次敏感隔离。
  - **离线复盘暴露 3 项关键通用瓶颈**：
    1. **DSH `bash` 非零退出仍报 `isError=false`**：60 次 `bash` 中 11 次真实失败（含 `[exit code: 1]`、`[killed by signal: SIGTRAP]`、`ModuleNotFoundError`、Team ID 签名冲突等）全被 `observe()` 误判为 `ok=true`，导致 **8 次真实 `pitfall` 提议被拒**（`missing_supporting_evidence`）、`bash` 的 `on_error` 召回 0 次触发。
    2. **微窗口切段 + 长文档截断压抑项目工作流**：`skill`（1/1）、`read`（18/35）、`write`（4/5）超 1,200 字截断；每 4–12 步切段导致无任何提取调用能看到全轮宏观阶段骨架与产物约定，同步等待偏长（368 s）。
    3. **14 次 `feedback` 被拒**：T1 报错中断未留 `p1`，T2 的用户持久操作约束被反复提议为 `feedback` 又因缺 `p1` 被拒。
- **通用宏观工作流原型离线 + 2 次真实回放对照完成**（[macro_workflow.py](experiments/autonomous/macro_workflow.py) · [离线摘要](experiments/autonomous/runs/macro-workflow-offline-20261231T064747Z/summary.json) · [真实对照](experiments/autonomous/runs/macro-workflow-live-20261231T064827Z/summary.json)，正式插件与正式库未改）：
  - 单测 3/3 通过。DSH 失败尾标检测在 `49b5ec57` 检出 11/11 次被 `isError=false` 掩盖的真实 `bash` 失败，在 `9095294f` 检出 7/7 次；两轨迹脱敏骨架大小约 16 KB，隐私正则命中 0。
  - 2 次真实 `pem-gateway / DeepSeek-V4.1-Flash` 调用（合计 25,407 Token、42.1 s，HTTP 200，无安全护栏拦截）在**零投标硬编码**下均直接提炼出 2 条高质量项目级 `workflow`（四目录分层、阶段 0–6 与大纲/模板确认闸门、蓝/红/原样三档标注、不编造与用户决策点、证据链核验与红色清零出标，且诚实标明后半程尚未执行，零公司名/人名/项目名/隐私泄漏）。
  - 同时低成本暴露两处小工程细节：① `max_tokens=4096` 因推理占 2,394–2,669 Token 导致第 2 条末尾几行被 `finish_reason=length` 截断，需放宽至 `8192`；② `49b5ec57` 中模型将 `when` 返回为字符串数组，校验层需支持数组规范化拼接。
  - 下一步：待用户确认是否将四项经实证的通用能力合入正式插件 `v0.9.0`（DSH 失败尾标识别、微观+宏观 `workflow` 双层提取、`maxTokens=8192` 与 `when` 规范化、以及 `pre_task` 优先 `workflow`+互补策略与 `on_error` 放宽至 3 次的分层召回），跑通全套离线/原生 DSH 回归后再做 Desktop C 组对照验证。

### v0.8.3 实现与离线回归（同日）

已定位真实环境下 PEM 记忆库始终为空的决定性根因：`/Users/yuweishen/.dsh/storages/pem.json` 为已存在的 0 字节文件（mtime `Dec 31 10:25`），`dsh-storage-json` 仅在文件不存在（`ENOENT`）时懒初始化，面对 0 字节文件抛出 `StorageError [malformed-medium]`。旧版 `plugin/index.js` 捕获该错误后仅记一条未落盘的 `warn`，仍注册 7 个工具（`experience_ping` 仍报 `ok`）并提前 `return` 跳过 `installAutonomy()`，导致 `9095294f` 与 `6c33eff4` 全程未注册自主钩子（两条轨迹中 `step/end -> step/start` 均无提取阻塞，仅 9–11 ms）。

已完成正式插件升级至 `v0.8.3`（尚未操作 Desktop 删除 0 字节 `pem.json` 或重载）：
- 显式声明 `inject = ['tools', 'storageDomain']`，消除启动竞态。
- `experience_ping` 新增 `status`（`ok`/`degraded`）、`storageReady`、`autonomyInstalled`、`diagnosticsEnabled` 与脱敏 `issue`。
- 新增持久化脱敏 JSONL 诊断模块 [plugin/autonomous/diagnostics.js](plugin/autonomous/diagnostics.js)（默认写入 `<DSH_HOME>/logs/pem-diagnostics.jsonl`），覆盖启动健康、提取触发/跳过、分段证据/截断/隔离数、模型耗时/Token/`finishKind`、逐条决策校验拒绝原因、落盘结果、召回/精排及完整错误分类，严格脱敏凭据/PII/用户目录。
- 默认精排 `rerankMaxTokens` 放宽至 `1024`，新增 `parseModelJson` 容错解析。

离线回归全通（0 付费）：
- 单元测试 **28/28**（`npm --prefix plugin test`）。
- 集成测试 **26/26**（Desktop Electron 依赖）。
- 原生 DSH 0.4.0-rc.1 模拟测试（[summary.json](experiments/autonomous/runs/plugin-v083-7m_phtvv/summary.json)）：15 项全通（含脱敏诊断日志核验与 0 字节 `pem.json` 启动故障回归，耗时 15.5 s，付费 0）。

4 请求最小化网关流式对照（[probe_gateway_stream.py](experiments/autonomous/probe_gateway_stream.py)）：
- 首次沙箱阻断直连 IP（[gateway-stream-probe-20261231T055630Z](experiments/autonomous/runs/gateway-stream-probe-20261231T055630Z/summary.json)，0 Token）；
- 首次真实网关请求因英文强制命令措辞（`"Call the bash tool ONCE ... literally:"`）4/4 触发上游 `HTTP 400 guardrail_violation`（[gateway-stream-probe-20261231T055651Z](experiments/autonomous/runs/gateway-stream-probe-20261231T055651Z/summary.json)，0 Token）；
- 改为自然中文编程请求后 4/4 返回 HTTP 200（[gateway-stream-probe-20261231T055727Z](experiments/autonomous/runs/gateway-stream-probe-20261231T055727Z/summary.json)，4 请求、1,780 Token）：`python3 - <<'EOF'`（流式与非流式）、`cat <<'EOF'`、`python3 -c` 均输出完整有效 JSON。对比发现通过用例的原始 SSE 为单 token `" <<"`（带前导空格），而历史 22/22 失败尝试均先输出独立 `" "` 后接 67–196 个空分片，已排除“所有 heredoc 必败”与 DSH 适配层问题；后续若需进一步定位仅剩“独立空格后 `<` 开头 token 或长脚本触发服务端流式解析”假设。

下一步：等待用户在终端备份并移除 0 字节 `~/.dsh/storages/pem.json`，在 DSH Desktop 重新加载 PEM v0.8.3 并核对 `~/.dsh/logs/pem-diagnostics.jsonl` 启动记录。

## 归档 · 正式插件 v0.8.2 敏感证据隔离，Desktop 已重新加载

已确认插件与组件开启，投标助手新会话选中 pem-gateway / DeepSeek-V4.1-Flash，两个中文版技能均可见。用户选择从头重跑 B 组。旧会话 9095294f 两轮失败轨迹已复制，.work 和生成的项目目录已[归档并逐文件校验](experiments/autonomous/runs/bid-interrupted-20261231-9095294f/summary.json)。原始资料、技能和说明文件未变，说明.txt 提到 bid-writer，评估自主选择技能时需查阅顺序。准备时 6c33eff4 为零轮，pem.json 为 0 字节，未发起模型请求。

B 组重跑 6c33eff4 第 1 轮中断。第 1 步加载 bid-writer，第 3 步读取说明；第 5–7 步共 15 次自动重试，第 7 步最终 INVALID_TOOL_ARGUMENTS。16 次失败均在 Python 标准输入参数后收到残缺 JSON。完成 10 次工具调用，pem.json 仍为空。DSH 自带 Python 3.12 本地以 GBK 读取三包文件名成功，未重试模型。若补充脚本调用约束续跑，另计人工辅助。

6c33eff4 第 2 轮人工辅助续做在主模型第 1 步以 PI_AI_ERROR / content_filter 结束，工具调用 0，正式库仍为 0 字节，未自动重试。返回未提供触发片段。

6c33eff4 离线诊断。首轮 16 次失败的 Bash 参数均止于 Python 标准输入后空格，随后为空分片。[DSH 本机模拟](experiments/autonomous/runs/bid-stream-cmst8x2n/summary.json) 工作区写入模式单行、完整 heredoc 均输出 42，空分片复现 INVALID_TOOL_ARGUMENTS。首次模拟误分辅助请求，只读对照限制临时文件。未取真实网关原始流。原轮次以模拟 skip 回放，第 4、6 步形成两包共 8 条详细证据，6 条截断，无隐私命中，不能确定真实提取响应。第 2 轮主模型 content_filter 无定位字段。未发真实请求。

用户输入敏感或拒绝记录时整轮跳过。执行中命中则隔离对应调用、切分证据并停用后续助手回答，继续处理通过检查的工具。未修改网关，未重发任务或写正式库。上次主请求 HTTP 400 未给出触发片段，不能从 PEM 命中推断原因。

[投标第 2 轮本机回放](experiments/autonomous/runs/plugin-v082-hb4mu2en/bid-privacy.json) 仅以原工具事件和用户输入驱动新版钩子，关闭召回，模拟提取一律 skip。91 次工具结果中隔离 8 次，形成 22 个模拟请求，81 条工具详细证据中有 61 条在第 19 步之后，最后到第 85 步。无真实模型调用，实际经验数和费用未知。单测 24/24、集成 24/24。[隔离 DSH 模拟](experiments/autonomous/runs/plugin-v082-hb4mu2en/summary.json) 14 项共 48 次本机请求（主任务 30、提取 8、精排 10），累计 12193 ms，无真实 Token 计量，付费 0。合成样例隔离 1 条后保存 2 条，保留 HTTP 400 回归。

## 归档 · 正式插件 v0.8.1 阶段写入，Desktop 已重新加载

Desktop 插件与组件开关均已开启，投标旧会话选中 pem-gateway / DeepSeek-V4.1-Flash。对旧会话第 2 轮离线检查，当前隐私正则首次命中第 19 步工具结果（共 6 次命中），与第 89 步网关拦截的因果关系未知。每条有效决策在下一页或主请求前写入，后续失败不回滚。工作区、敏感内容和证据校验保留。未重试投标任务，未修改正式记忆库，未补写历史失败轮次。当前阶段未完成提取的内容仍可能丢失。

单测 24/24、集成 21/21。[隔离 DSH 模拟](experiments/autonomous/runs/plugin-v081-ssva8ujs/summary.json) 13 项，43 次本机请求（主任务 26、提取 7、精排 10），任务累计 11656 ms，无真实 Token 计量，付费 0。首次绑定本地端口被沙箱阻止，授权后通过。模拟主请求 HTTP 400 前磁盘新增 2 条，进程退出后保留 2 条。真实投标质量待验证。

## 归档 · 正式插件 v0.8.0 分段多条提取，Desktop 已重新加载

投标助手 B/C 实验前，已取消自动提取的每轮单条、频次配额与 256 条工具结果截尾。分段暂存、成功结束才写入，详见[插件说明](plugin/docs/DETAIL.zh.md)。同名离线原型仍冻结。未改正式库，未重试投标任务。已在 Desktop 核对 v0.8.0 插件和组件均开启，投标助手新会话可见中文版 bid-writer 与 grilling，选中 pem-gateway / DeepSeek-V4.1-Flash。网关已在实际任务中响应，完整费用与收益待验证。

投标 B 首轮（会话 9095294f）失败。已调用 bid-writer 并查看目录、说明与压缩包列表。第 5 步首次及 5 次自动重试均在 python(3) - 后收到不完整 bash 参数，INVALID_TOOL_ARGUMENTS，命令未执行。未成稿，pem.json 仍为 0 字节。未自行重试。若用户补充工具调用约束后继续，标记为人工辅助恢复。C 组隔离时留意说明.txt 显式提到技能，全局 grilling 仍可能回退生效。

投标 B 同会话第 2 轮人工辅助恢复后，第 88 步写入 .work/parse_company.py，第 89 步主请求返回 HTTP 400 guardrail_violation（messages），未指明触发片段。已解压 19 份模板，成稿目录空，pem.json 仍为 0 字节。保留现场，未重试；后续续做须区分辅助恢复与独立完成。

单测 24/24、集成 18/18，通过模拟验证 265 个工具结果、单页 15 项、分页去重、隐私与中断丢弃。[最终原生 DSH 模拟](experiments/autonomous/runs/plugin-v080-dwx6cchc/summary.json) 12 个任务，39 次本机请求（主任务 23、提取 6、精排 10），任务累计 10679 ms，真实 Token 未计量，付费 0。双方法用例在最终回复前一次提取、完成后两条入库。首次沙箱无法绑定本地端口，授权后两轮隔离回归通过。敏感工具资料可导致整轮不写入。

## 归档 · 正式插件 v0.7.1 离线回归

用户已暂停 AppWorld，授权升级正式插件以测试其他任务。[插件说明](plugin/docs/DETAIL.zh.md) 跟踪实际配置。已合入里程碑提取、复合词检索、长任务支持和报错限次，新增中英文检索短语与 20 秒精排超时。保留显式工具、提示封装和工作区隔离，未迁移正式记忆。历史 AppWorld 变体与当前正式版有差异，旧评测外壳默认从当前插件复制，恢复实验前需另行固定基线。

单测 23/23、集成 14/14 通过。[原生 DSH 模拟结果](experiments/autonomous/runs/plugin-v07-jrht64v0/summary.json) 覆盖 11 个任务，包括中文写入后英文召回。35 次本机模拟请求（主任务 20、提取 5、精排 10），累计 9.632 秒，无真实 Token 计量，付费 0。此前一次沙箱无法绑定端口，一次模拟服务未识别新版提示，已改用共用提取标识。真实模型的索引生成质量、跨语言召回率与收益待验证。

v0.8.0 原型及既有结果维持冻结。暂停 P2、160 轮机制研究、23 轮试评、P3 与算法优化。以下历史条目的后续计划均由本次调整取代。

[当前入口与付费命令](experiments/autonomous/README.md) · [设计决策](DECISIONS.md) · [任务集](experiments/autonomous/config/eval.json)

## 2026-12-30 归档 · AppWorld train 10 对端到端对照完成（隔离变体 `v071` vs `v070` 基线）

[v071 批量报告](experiments/autonomous/runs/appworld-batch-live-20261230T094607895527Z/report.md) · [v071 摘要](experiments/autonomous/runs/appworld-batch-live-20261230T094607895527Z/summary.json) · [v070 基线报告](experiments/autonomous/runs/appworld-batch-live-20261230T083632482319Z/report.md)。同模型 `DeepSeek-V4.1-Flash`、同 10 对 `train` 场景、正式 `plugin/` 与正式记忆库保持零改动。10/10 快照哈希一致、10/10 B 初态与输入一致、27 个已完成会话全部独立；全批 489 付费请求、已知 5,462,356 Token（缺用量 6 会话；单列 A 学习 172 请求 / 1,831,103 Token / 提取 58,084 / 1,734.9 s；B_OFF 182 请求 / 2,309,770 Token / 1,602.3 s；B_ON 135 请求 / 1,321,483 Token / 精排 3,853 / 1,066.0 s）。

- **漏斗对比（`v070` → `v071`）**：
  - `plugin_trace_error`（64 工具上限）：**3 → 0**；`skip=boundary`：**0 → 0**；提取截断（`finish=length`）：**0**。
  - 写入 `active tool_method`：**0/10 → 7/10**（其余 3 对全因外部网关 `content_filter` 中断，未受拦截的 A 7/7 全部写出高质量英文方法）。
  - `B_ON` `pre_task` BM25 命中：**0/10 → 7/7**（已写入 7 条 100% 命中，其中 `29caf6f`/`34d9492` 在 B_ON 异常前已由 `headless.log` 证实命中并选中）。
  - `B_ON` 精排选中：**1/10（误注 pitfall）→ 4/7**（`ccb4494`、`3c13f5a`、`29caf6f`、`34d9492`）；最终完整送达并跑通：**2/10**（`ccb4494`、`3c13f5a`）。
- **配对结果（严格区分整体与已注入子集，不把未注入波动算作收益）**：
  - **全部可比配对（8/10 对）**：OFF **5/8（62.5%）** → ON **8/8（100.0%，+37.5%）**（ON 独对 3、OFF 独对 0、均正确 5），平均质量 `0.948 → 1.000`，平均步数 `-2.88`、工具 `-5.75`、错误 `-3.0`、耗时 `-30.1 s`。但其中 **6/8 对未实际注入**（未注入子集 OFF 4/6 → ON 6/6，仅代表采样波动）。
  - **实际注入子集（n=2，关键证据）**：OFF **1/2（50%）** → ON **2/2（100%）**，平均步数 `-4.5`、错误 `-3.0`、Token **`-17,277`**、耗时 **`-64.4 s`**。
    - `ccb4494`（双方 5/5）：B_ON 避开了 B_OFF 开局 3 次未认证 Spotify 401 报错并显式执行了记忆中的 `spotify.show_song_privates` 复核（清晰采用线索），工具 `39→36`、错误 `11→4`、Token **`-74,054（-32.4%）`**（精排仅耗 412 Token）、耗时 **`-91.6 s（-44.7%）`**。
    - `3c13f5a`（跨账单类型：电费→网费）：B_OFF 5/6（多传 `answer` 失败）→ B_ON **6/6（ON 独对）**，步数 `24→18`、耗时 **`-37.2 s（-24.9%）`**，工具 `51→61`、Token `+39,500`。
- **新暴露的 3 项注入率瓶颈（导致 7 条已写方法中 5 条未能完整送达）**：
  1. **第三方网关安全护栏误拦（2/7，`29caf6f`/`34d9492`）**：两对 `pre_task` 精排均已选中，但在注入 `[PEM参考|...]` 叠加步骤中的 `password`/`credential` 字样后，主请求第 1 步即被网关 `400 guardrail_violation`（误判“越狱/提示注入风险”）拦截；另有 3 对 A 撞网关 `content_filter`。
  2. **精排 8 秒超时（1/7，`cf6abd2`）**：`pre_task` 精排在 `8,059 ms` 被默认 `rerankTimeoutMs=8000` 掐断。
  3. **反向/变体子任务精排拒注（2/7，`6ea6792` Accept→Deny、`e85d92a` most→least）**：A 提取的标题/条件偏窄，精排保守返回 `null`（防负迁移但也错过复用的登录/查接口流程）。
- **下一步**：待用户决定是否先在隔离变体修复第 1/2 项工程瓶颈（调整注入封装格式避免网关护栏误判、将 `rerankTimeoutMs` 放宽至 20 s），再确认扩批或验证范围；正式 `plugin/` 仍维持 v0.7.0 不变。

## 2026-12-30 AppWorld train 首轮 10 对批量真实评估完成（v0.7.0 基线）

[批量报告](experiments/autonomous/runs/appworld-batch-live-20261230T083632482319Z/report.md) · [批量摘要](experiments/autonomous/runs/appworld-batch-live-20261230T083632482319Z/summary.json) · [清单](experiments/autonomous/runs/appworld-batch-live-20261230T083632482319Z/manifest.json)。DeepSeek-V4.1-Flash，PEM v0.7.0 正式插件未改，正式记忆库未改。10/10 对全部落盘（551 付费请求、已知 6,368,967 Token、缺用量 5 会话，学习 A 单列 173 请求 / 1,898,944 Token / 1,255.6 s；B_OFF 190 请求 / 2,061,983 Token；B_ON 188 请求 / 2,408,040 Token）。运行时 `aggregate_batch` 在汇总缺失用量时因 `None` 报 `TypeError` 仅中断顶层刷新，10 对原始文件全部保留；已修复 `appworld_eval.py` 与 `evaluate.py` 两处离线后处理 bug 并补测通过，离线重算顶层报告（未覆盖任何单对原始记录）。

- **评测外壳修复已生效**：`skip=boundary` 由 100% 降至 **0/10**，`manual_memory_call` 由 100% 降至 **0/30 会话**。
- **配对主结果（原始可比 6/10 对，另 `302c169` 的 `B_OFF` 实际已完成 8/8 但触发旧版 `fingerprint` `TypeError`）**：OFF 官方完全成功率 **5/6（83.3%）** vs ON **3/6（50.0%）**，差值 **-33.3%**（ON 独对 1、OFF 独对 3、均正确 2）；质量均值 `0.967 → 0.938`。但必须注意 **6 对可比样本中有 5 对实际未发生任何注入**（仅随机采样波动），**全批 10 对中仅有 1 对（`6ea6792`）在 `B_ON` 实际注入**（双方均 6/6，ON 工具 `+20`、Token `+366,499`、耗时 `+239.0 s` 并触顶 64 工具上限）。
- **核心发现（暴露 PEM v0.7.0 在多步状态任务上的四项真实瓶颈）**：
  1. **提取证据 6 条配额裁掉核心步骤（0 条 `method` 写入）**：A 发起 8 次提取，4 次成功任务（`302c169`/`cf6abd2`/`e85d92a`/`60d0b5b`）全部返回 `skip`，模型明确指出“核心操作步骤被省略、仅见 API 文档与收尾回执”；另 4 次仅写出通用中文 `pitfall`（`6ea6792`/`7d7fbf6`/`29caf6f`/`ccb4494`），**10 对中 `method` 写入为 0**。
  2. **跨语言 BM25 与 `pitfall` 仅 `on_error` 召回导致注入率仅 1/10**：4 条中文 `pitfall` 在 `pre_task` 全部不参与召回（0/10 候选）；`on_error` 中 `7d7fbf6` 因中文经验与英文报错零词项命中、`ccb4494` 3 次精排全拒、`29caf6f` 2 次精排遭遇网关 HTTP 400，仅 `6ea6792` 第 5 次精排注入。
  3. **单轮 64 次工具上限截断**：3 个长会话（`6ea6792/B_ON` 72 次、`34d9492/A` 117 次、`3c13f5a/B_ON` 64 次）触及 `learn.js` 64 次工具硬上限报 `plugin_trace_error`。
  4. **外部网关 `content_filter` 与 HTTP 400**：3 个会话（`60d0b5b/B_OFF`、`34d9492/B_ON`、`3c13f5a/B_OFF`）被网关 `finish_reason=content_filter` 中断，2 次 `pem_rerank` 报 HTTP 400。
- **阶段 1 离线验证（实验隔离变体 `v071`，正式 `plugin/` 零改动，0 付费）**：已在 [variants/v071/](experiments/autonomous/variants/v071/) 落地 4 项最小通用修复（12 槽去重里程碑 + 全轮 `timeline`、任务同语种提取 + 复合标识符子词 BM25、解除 64 工具硬中止、报错精排限 2 次 + 提取超时 60 s），并完成 10 条真实 `A` 轨迹离线回放（[离线对比报告](experiments/autonomous/runs/replay-v071-offline-20261230T093724167051Z/report.md)）：`plugin_trace_error` **1 → 0**，准入提取 **9/10 → 10/10**，详细证据核心非文档操作覆盖率 **17.2% → 87.6%**，全轮概览覆盖率 **0% → 100%**，平均输入 **17,345 字符**。
- **阶段 2 真实提取回放达标（10 次真实调用，正式 `plugin/` 未改）**：[阶段 2 报告](experiments/autonomous/runs/replay-v071-live-20261230T094020300086Z/report.md) · [摘要](experiments/autonomous/runs/replay-v071-live-20261230T094020300086Z/summary.json)。DeepSeek-V4.1-Flash，10 请求、79,377 Token、123.9 s。`active method` 写入从 v0.7.0 **0/10 升至 6/10**（10/10 均尝试 `add:method`，0 `skip`），**6/6** 在对应真实 B 题面实现 `pre_task` BM25 命中（v0.7.0 为 0/10），`on_error` 命中覆盖 5/5 有错样本，凭据/邮箱/引用泄漏 **0**。同时低成本暴露两处小缺陷：3 条因 `maxTokens=2048` 被推理 Token 占满截断（`finish=length`）、1 条因 JSON 过长缺 `refs` 被拒，以及 4 条把 `show_account_passwords` 误写为单数 `show_account_password`。已在隔离变体 `v071` 将提取 `maxTokens` 提至 `4096` 并收紧 `ok=true` 精确拼写与紧凑 JSON 约束。
- **阶段 3 已完成**：见上方最新一条记录（`appworld-batch-live-20261230T094607895527Z`），勿重复执行。

## 2026-12-30 AppWorld pilot 首轮真实模型试验完成（零写入且对照无效，暴露两项阻断）

[真实报告](experiments/autonomous/runs/appworld-live-20261230T081135756489Z/report.md) · [摘要](experiments/autonomous/runs/appworld-live-20261230T081135756489Z/summary.json)。DeepSeek-V4.1-Flash，真实 DSH 0.4.0-rc.1 + AppWorld，3 个独立会话、B 两组初态与输入哈希一致、快照哈希核验一致，46 次付费请求、377,771 Token（总未命中输入 24,015、缓存输入 339,840、输出 13,916 含推理 7,525）、总进程耗时 239.88 秒，0 缺用量。正式插件、正式记忆库与原始运行均未改动。

- **主结果**：`B_ON` 未优于或省于 `B_OFF`，且本轮因三组均触发 `manual_memory_call` 被评估器判为**不可比较**（`valid=0/1`），同时冻结库为空（`B_ON` 零注入），属于空库对空库波动。官方检查 `B_OFF` 与 `B_ON` 均为 **7/8**（7 项闹钟状态全过，均因 `supervisor.complete_task` 传入字符串 `answer` 而非 `null` 失败）；工具调用 `29` vs `35`、错误 `6` vs `4`、重复错误 `1` vs `1`、Token `125,330` vs `131,947`、轮次耗时 `67.86s` vs `79.11s`。单列 `A`（`302c169_1`）：**8/8**，17 步、27 工具调用（5 错、0 重复）、120,494 Token、70.06 秒，提取调用 0 次。
- **两项关键阻断**：① **`A` 零写入（`pem: skip=boundary`）**：`appworld_worker.py` 对 `api_docs` 跳过字段重写，`phone.login` 与 `supervisor.show_account_passwords` 文档 `response_schemas` 含字面 `"access_token":` 与 `"password":`，命中正式插件 `learn.js` 的 `sensitive` 隐私正则，将 `trace.private` 置为 `true` 阻断提取（`B_ON` 4 次自动检索均返回空候选、0 精排、0 注入，无法判定采用）。② **全员 `manual_memory_call`**：禁用宿主工具后工具栏仅剩 `appworld` 与 `experience_*`，真实模型在 3 个会话首步均主动调用了 `experience_search`（全返空），触发评估器对照失效判定。
- **任务价值与下一步**：`pilot` 本身无天花板，真实模型在前 9–11 步反复在登录认证与 `show_account_password`（应为复数）踩坑，且 B 两组均因未读 `complete_task` 文档丢分（而模型首次 `show_alarms` 即主动传 `page_limit=20`，未漏分页）。按用户决策，已保持正式 `plugin/` 零改动，仅在评测外壳完成两项防误杀修复并打通批量评估与断点续跑（[入口](experiments/autonomous/appworld_eval.py) · [测试](experiments/autonomous/tests/test_appworld.py) · [离线批量报告](experiments/autonomous/runs/appworld-batch-mock-20261230T083152103751Z/report.md)）：① `appworld_worker.py` 同步脱敏全部 10 个 App 的 `api_docs` `response_schemas`（0/全量文档命中 `sensitive` 正则）与运行期邮箱引用；② `appworld_eval.py` 实验副本隐藏显式 `experience_*` 工具，支持 `--batch`/`--split`（`train` 30 对、`dev` 19 对、`train_dev` 49 对、`test_normal` 56 对、`test_challenge` 139 对、`all` 244 对）、`--limit`、`--workers` 与 `--resume` 断点续跑。等待用户选定批量规模并确认付费预算后执行。

## 2026-12-30 AppWorld 离线接入完成（历史记录）

[入口及预算](experiments/autonomous/README.md) · [任务对](experiments/autonomous/config/appworld.json) · [离线报告](experiments/autonomous/runs/appworld-mock-20261230T080401426454Z/report.md)。只做 A → 冻结 → B OFF/ON，暂缓干扰与负迁移。正式插件和记忆库未改。以下旧计划不重复执行。

- 已安装 AppWorld 0.1.3.post1，数据 0.1.0。真实 DSH 和真实 AppWorld，模型由本地脚本模拟。三次各 11 个环境调用，官方状态检查各 8/8，独立会话、同一 B 初态，0 异常、0 付费。模拟提取 1 条 active，ON 注入，未验证真实模型能否自主学习、采用或获益。
- 早期脚本仅读默认第一页，A 漏掉目标，仅 1/8（[失败证据](experiments/autonomous/runs/appworld-mock-20261230T080204597651Z/worlds/A/score.json)）。首选 302c169_1 → 302c169_3，两个实例都有第一页外的目标，不同对象和时间偏移。真实运行只给原题与通用工具，禁止传入脚本步骤。该组仅检验近迁移。
- 首轮仅 pilot，预估 40–65 次请求、21–54 万 Token，官方 Flash 未命中缓存参考约 0.24–1.32 元，项目网关可能不同。用户确认后自行执行。收到“完成”先查最新 runs/appworld-live-*/summary.json、report.md、worlds/*/score.json，不默认重试。

## 2026-12-30 第一组真实 Agent 自动评估完成

[真实报告](experiments/autonomous/runs/eval-live-20261230T074359678630Z/report.md) · [摘要](experiments/autonomous/runs/eval-live-20261230T074359678630Z/summary.json)。核验任务集与冻结快照哈希、7 个独立会话及逐请求用量，26 次请求，111,567 Token，104.372 秒，0 异常。A 自主写入 1 条 active，B、D 选中并注入，C 有候选但精排拒绝。未验证实际采用。

- OFF/ON 各 3/3，均 16 次工具调用，均无错误。测试合计 42,855 → 51,187 Token（+19.4%），轮次耗时 29.32 → 38.52 秒（+31.4%），不含 A。仅说明本次没有测到收益，不能外推到其它任务。
- B 两组均列目录后读完相同 7 个文件，OFF 一批、ON 两批，3 → 4 步。D 的回退规则已被 A 的条件式经验覆盖，未形成强冲突。当前任务组保留作流程回归。
- 此轮暴露天花板效应，后续改用 AppWorld 检验状态操作。下文历史首组运行指令已完成，不重复执行。

## 2026-12-30 第一阶段自动评估已打通（原生模拟）

[执行器](experiments/autonomous/evaluate.py)复用 benchmark 的 DSH、计量代理、native_pilot 的隔离安装与 benefit 的双项评分。A 默认学习，两臂同插件和工具，OFF 关自动记忆、ON 从冻结库召回，测试不再提取。B 同类运费结算、C 日程查询、D 撤销口径变化。自动记录结果、工具、重复错误、Token、耗时和检索到注入链路。采用、相关性及因果负迁移仍未知。

- 8 项单元测试和 2 项真实 DSH + 本机模拟模型集成测试通过。[有学习报告](experiments/autonomous/runs/eval-mock-20261230T074117898209Z/report.md) 7 会话、26 请求、7,280 模拟 Token、14.404 秒，仅 B_ON 注入。[空库报告](experiments/autonomous/runs/eval-mock-20261230T074132996309Z/report.md) 7 会话、22 请求、5,720 模拟 Token、14.187 秒，A 返回 skip，所有对照照常出分。首轮报告格式异常保留在 eval-mock-20261230T073941068225Z，已修复。脚本答案不能证明真实增益。冻结 P2 哈希一致，正式插件与日常库未变。
- 未调用付费模型。下一步由用户确认并运行首组，预计 25–40 次请求、13–25 万 Token，官方 Flash 参考价 0.16–0.68 元，实际网关费率未知。执行后先查最新 eval-live-*/summary.json、report.md 与异常，不默认重试。

## 下方为历史记录

## 正式插件版本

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

## v0.7.0 自主触发开关对照与全量离线盘点

[实验报告](experiments/autonomous/runs/p01-20261229T110339601470Z/报告.md) · [原生开关对照](experiments/autonomous/runs/host-control-tyyq36t4/summary.json)。同一任务在真实 DSH + 模拟模型中，提取关/开分别写入 0/1 条；同库召回关、精排拒绝、精排选中仅最后一组注入，无经验工具调用。历史 138 个源会话中 121 个贡献 585 轮，默认 386 次模拟提取请求，任务前查库 585 次、报错后 345 次，关自动功能均为零。关闭节费净次数不变，6 轮决定改变。19 个超长轮次因 64 次工具上限停止跟踪。离线假模型不验证提取质量和实际收益。未改正式插件、未调用付费模型。下一步优先诊断长轨迹和预算排挤。

## v0.7.0 提取基线冻结记录（后续 386 次已归档）

按用户决定先保留原机制，首批仅 8 次，结果以后续用。[说明](experiments/autonomous/README.md)及 [冻结计划](experiments/autonomous/runs/baseline-v070-20261229T111329779879Z/plan.json)。386 个请求点离线核对完成，7 项适配和复用测试通过。两数据源各 4 次，基础输入合计 49,691 字符，不含后续已有经验。仅在会话分支内累积，关闭检索精排。项目网关为非本机 HTTP，输入仍可能含代码及路径。无真实调用，待查同目录 live/summary.json。首次离线进程关闭超时已修复，模拟候选不保证有词项命中，覆盖测试用同一可匹配样本分别验证合并与替换。

## 首批真实提取中断与恢复

[首批现场](experiments/autonomous/runs/baseline-v070-20261229T111329779879Z/live/summary.json)。已请求 2/8，合计 9,338 Token。首条 skip，第二条 finish_reason=length，2,048 个输出 Token 中推理占 1,990，JSON 不完整，记 truncated 且未写库。原始失败、旧脚本和摘要留在 before-resume/，只修正批处理与计费汇总，冻结插件、提示和参数不变。9 项离线测试通过。原两条已离线确认无重发，续跑 --live --limit 8 仅余 6 次。完成后 complete_with_anomalies 属预期。

## v0.7.0 首批真实提取已完成

[核验](experiments/autonomous/runs/baseline-v070-20261229T111329779879Z/live/核验.md)。8/8 归档，24,442 Token，约 54.66 秒。5 skip、1 截断、2 add 提议，实际新增 1 条 active。第 3 条 HTTP 403 的工具本身标为成功，pitfall 被拒；第 4 条读取代码成功和用户提供 200 不能证明端到端方法奏效。全部 existing 为空，无合并、替换或收益证据。前两条与续跑前备份一致。未扩大付费范围，原基线未改。

## 2026-12-30 累计 50 次基线已准备

用户同意从 8 次扩到 50 次。[计划](experiments/autonomous/runs/baseline-v070-20261229T111329779879Z/plan-50.json)保留首批，两来源各新增 21 次，单会话最多新增 3 次。累计 23 个会话，50 个不同轮次哈希。10 项测试及 50 点离线回放通过，模拟续跑验证新增 42 次、再次运行新增 0 次。首批实测文件未改，正式插件未改。新增基础输入 322,191 字符，按首批输入比例与平均输出约 15 万 Token，未含额外既有经验上下文。等待用户执行 --live --limit 50 后核查 live/summary.json 和 live/comparison-50.json。
## 2026-12-30 累计 50 次提取基线已归档

[摘要](experiments/autonomous/runs/baseline-v070-20261229T111329779879Z/live/summary.json)及[分组对照](experiments/autonomous/runs/baseline-v070-20261229T111329779879Z/live/comparison-50.json)。50 次中 47 次收到响应，17 次 skip、6 次截断、24 次提议新增，实际写入实验库 18 条（17 active、1 observe）。另有 2 次 HTTP 400、1 次断连，三次用量未知。已知 173,804 Token，累计约 387 秒（含 3 次耗时估算）。9 次带入已有经验。仅评估提取，未验证任务收益。

第 50 条按原始断连记录离线归档，未重发。基线执行器对单条请求错误和无效响应记录后继续，6 项基线测试通过，含连续故障及续跑不重发。原记录保留，未改正式插件。

## 2026-12-30 v0.7.0 全量真实提取基线已完成

[摘要](experiments/autonomous/runs/baseline-v070-20261229T111329779879Z/live/summary.json) · [分来源与决策对照](experiments/autonomous/runs/baseline-v070-20261229T111329779879Z/live/comparison-386.json)。冻结计划 386 个不同触发点全部归档，输入哈希逐项一致，前 50 条结果与扩批前副本逐字节一致。新增 336 条，新增已知 1,372,499 Token。累计已知 1,546,303 Token，累计请求耗时约 55.7 分钟（3 次估算）。7 次 HTTP 400 和 1 次断连均来自 agent-traces，用量未知。

378 次收到响应，135 次主动跳过、50 次截断、3 次无效，190 次建议写入中 142 次实际生效（新增 137、合并 4、替换 1）。pi-web 88/225，agent-traces 54/161。48 次未生效提议的原因待核查。仅验证历史回放中的自主触发与真实提取，未验证后续检索、采用及任务收益。

## 2026-12-30 有无 PEM v0.7.0 主 Agent 耗时与 Token 对照基准已完成

[基准报告](experiments/autonomous/runs/perf-live-20261230T033115308489Z/report.md) · [原始摘要](experiments/autonomous/runs/perf-live-20261230T033115308489Z/summary.json) · [脚本](experiments/autonomous/benchmark.py)。DeepSeek-V4.1-Flash，真实 DSH 0.4.0-rc.1 + `MeteringProxy` 精确计量（代理与 DSH `step_end` 用量零误差），共 22 个独立会话（2 学习 + 4 题 × 2 轮 ABBA 交叉共 20 评测），0 报错、22/22 全对、0 次手动调用 `experience_*` 工具，累计 355,396 Token、进程总耗时 312.16 秒。离线模拟验证在 `perf-mock-20261230T032617957545Z`。

- **静态开销**：本地插件启动/退出差极小（`startup` `646.7` vs `636.6–679.9 ms`），但 7 个未调用的 `experience_*` 工具固定增加 **`+5,145 B` / `+1,168 Prompt Token/步`**（首步 Prompt `+38%`，热缓存后多落入 `cached_tokens`），导致仅 `conserve` 跳过的单次查询 `E1` 总 Token 也增加 `+36.3%`。
- **同步阻塞 LLM 开销**：有库时（仅 2 条记录）BM25 因共享“目录/当前”等通用词使 8/8 评测会话（含 4/4 无关题 `E1`/`E2`）全部触发前置 `pem-rerank`，虽 100% 精准拒注/命中，但每题首步前阻塞 **`+2.69–3.48 秒`**、耗 `585–695 Token`；非单查任务收尾 `agent/turn-stopping` 同步提取再阻塞 **`+3.86–7.03 秒`**（学习题 `+13.3–15.8 秒`）、耗 `1,213–2,813 Token`（已命中且无报错的 `E3`/`E4` 仍花 ~4 秒返回 `skip`）。
- **端到端结果**：4 题总耗时（`turn_wall_ms`）`PEM_COLD` 增加 `+16% ~ +51%`，`PEM_WARM` 增加 **`+58% ~ +136%`**；总 Token 增加 `+28% ~ +72%`。`E3` 命中经验后读取调用减少 `-32.3%`（`15.5 → 10.5`），但因无插件单步并行读完未减步数；`E4` 因无插件先读源码且提取规则保守仅减 `0.5` 步，收益被上述三项开销完全覆盖。未改正式插件，下一步待用户决定优先压降哪项开销或设计真正需多轮试错的任务集。

<a id="v080-current"></a>

## 2026-12-30 v0.8.0 P0 修订及 P1/P2 离线原型

[规范与复现](experiments/autonomous/v080/README.md) · [首次冻结回放](experiments/autonomous/runs/v080-offline-20261230T062832136573Z/summary.json) · [最新回放](experiments/autonomous/runs/v080-offline-20261230T063132202026Z/summary.json)。修正拒记指令漏拦及部分失败误判后，21 项离线测试通过。585 个不同轮次、386 份不同请求档案及源码哈希核验通过。最新回放 9.98 秒，新增模型调用及 Token 均为 0。未改正式插件与日常库。

- P1 冻结方案触发 407 次（含 12 探针），超出 386 次预算，未通过。19 个旧超长轮次全部保留摘要，18 个触发。其变更和检查候选保留 72/467、46/156，不等于全部关键证据保真。沿用原单评审 76 轮分层加权，触发精确率/召回率/负例触发率从 22.48%/56.47%/69.37% 变为 36.77%/91.54%/56.07%。事后敏感性分析中普通上限 3/10、关闭探针时为 385 次、38.78%/91.54%/51.46%，仅供独立复核，未改默认值。
- P2 190 份完整写入提议按原引用保守重判，180 observe、10 拒绝、0 active，另 196 份无完整写入提议。旧协议无目标绑定、作用域证明及修复建议分离，适配器不能凭旧字段给出 active。抽样中原 active 高价值 11 条均无法保留，未通过。20 条可单独验证失败事实，不证明解决办法有效。跨轮结算与后台验证仅有合成测试，未跑真实新版提取、持久化队列、检索或任务收益。
- 下一步先用独立同目标正反例补齐新证据绑定并验证，复核 385 次参数的泛化性。继续保留 v0.7 作为对照。


## 2026-12-30 v0.8.0 P2 第二轮证据绑定与独立复核

[分析与复现](experiments/autonomous/v080/README.md#7-p2-第二轮独立复核与事件回归) · [历史对照](experiments/autonomous/runs/v080-p2-20261230T070213697654Z/comparison.json) · [事件回归](experiments/autonomous/runs/v080-p2-20261230T070213697654Z/summary.json)。原 386 行既有字段全部一致。190 条旧提议仍为 180 observe、10 拒绝。104 条可评方法中，31 条引用变更后的检查候选，13 条有完整输出，0 条满足原通过判据。旧适配器还缺目标和范围。原高价值 11 条中 8 条混写失败事实和步骤，3 条方法未绑定验证。无法估计旧判据误拒率。

- 新增宿主任务清单与事件绑定、独立验证、失败事实分离、交错纠错和无注入后台验证。扩展反例暴露未入库改动造成的误撤、已注入误作独立验证等问题，已修复并保留失败结果。
- 32 项单元测试通过。193 个合成及受控命令行场景中应激活 25 条全部激活，其中 15 条由 observe 晋升（同任务 6、跨任务 6、用户确认 3）。9 次准确停用、75 次正确弃权，误升、漏升、错误归因及重复变更均为 0。历史及最新事件回放分别耗时 10.017 秒和 0.190 秒，新增模型调用和 Token 均 0。未修改正式插件、正式库或原始实验。
- 当前只验证单个结构化操作和受控检查器，未验证真实 DSH 覆盖、模型提炼质量、开放语言纠错或收益。先离线检查原生事件与独立验收项能否可靠绑定，再冻结提取协议和独立样本。保留 v0.7.0 对照。

## 2026-12-30 P2 冻结与机制可行性研究设计

[冻结清单](experiments/autonomous/runs/v080-p2-freeze-20261230T070943680342Z/manifest.json)核对 10 份代码和测试、7 份结果文件，清单 SHA-256 为 `3a802bb7a2bea20a19c2544561ec6e2984a11bb467c0e5c48ebc1125f978b6d8`。[方案 v1](experiments/autonomous/v080/README.md#feasibility)从 585 轮按来源和旧流程分层计划抽取 160 轮，覆盖未触发、skip、异常和完整提议。独立评估潜在价值及证据，再按当时可见信息逐层定位损失。旧评分混入验证条件，仅作事后对照。未执行正式抽样、语义评审或任何新模型调用。此前原生适配建议待研究结果再决定。

## 2026-12-30 真实轨迹语义试评准备完成

[实验说明及价格假设](experiments/autonomous/README.md) · [本机摘要](experiments/autonomous/runs/review-pilot-20261230T072554895886Z/summary.json)。正式 160 轮所在 74 个会话全部隔离。另选 26 会话各 1 轮，3 轮隐私隔离，23 份本地材料通过两遍输入结构及哈希核对。5 项测试通过，准备耗时 2.404 秒。19 份 pi-web、4 份 agent-traces，只有 2 轮可看后续，不能推断总体或延迟验证率。结构对照未判定经验语义。

计划单评两遍 46 次，常规约 63.68 万 Token，按官方 Flash 未命中缓存约 0.89–1.77 元，压力情景约 1.49–2.99 元。网关价格未知，6 份超过 32k，最长约 11.69 万。外发授权及网关能力未核实。当前只做本地准备，实际模型调用、Token 和费用均为 0。未改冻结 P2、正式插件或记忆库。
