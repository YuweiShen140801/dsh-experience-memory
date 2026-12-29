![PEM 插件块连接到返回 ping 信号的工具卡片](preview.svg)

## PEM — 流程经验记忆（v0.7.0）

v0.7.0 适配 DSH 0.4.0-rc.1，按工作区隔离运行在 `pem` 存储域（版本 1、表 `items`）上。无法解析可信工作区时自动跳过，永不退回全局共享存储。

### 免事前审批与自动分级治理

取消上线前逐条人工审批阻塞，改由客观证据来源决定使用资格，并用冲突熔断与时间衰减保护记忆库：

- `active`（直接进入自动注入与 `experience_search`）：有未截断成功工具证据的方法（`tool_method`）、有未截断失败工具证据的教训（`tool_pitfall`）、同会话用户明确纠错或偏好（`user_feedback`）、手动录入（`manual`）以及历史已复核记录（`reviewed` / `probation`）。
- `observe`（静默留痕，不自动注入）：纯文本假设（`hypothesis`）、复述已注入经验、或仅引用截断工具输出的记录；14 天无独立证据升级则自动失效。
- `disabled`（停用）：被新经验 `supersede` 推翻、累计 2 次冲突反馈、连续 60 天未命中/更新，或经 `experience_review` 暂停/退役。

### 提取：分层触发 + 合并演进

1. **本地结构门控（零措辞正则）**：先做隐私/凭据检测与工作区/中断隔离，按客观轨迹分为 `tools` / `followup` / `text` 三路。节费模式（`conserve: true`）跳过孤立单次只读查询；优先保留失败与改参重试对及末项实质结果，单条证据截断至 2,400 字符。会话内 12 轮证据哈希去重、6 轮最多 3 次、纯文本 3 轮 1 次。
2. **语义提取与合并**：附带当前工作区 BM25 粗排 Top-3 相似记录（及当前/上轮召回记录），单次模型调用输出 `skip` / `add` / `merge` / `supersede`，禁止固化单次样例数值、路径或答案。
3. **程序锁死权限边界**：模型不能自我提权；实际 `trustLevel` 与 `origin` 完全由引用证据的客观属性决定。

### 检索与利用：BM25 + 轻量精排 + 双时机注入

1. **两阶段检索（无手工领域词表）**：先按工作区语料做 BM25 + 字段加权（`when 0.35`、`title 0.25`、`content 0.20`、`preconditions 0.10`、`expectedEffect 0.10`，`unless` 永不正向加分）取出 Top-4；默认 `rerank: 'auto'` 下发一次轻量语义判定（核对 `when` 与 `unless`，超时或失败自动跳过不阻断任务），设为 `off` 则退回确定性词法门槛。
2. **双时机紧凑注入**：
   - **任务前（首步 `pre-step`）**：召回方法、偏好、复核与手动经验，最多 1 条；
   - **工具报错后（非首步 `pre-step`）**：按工具名与报错信息定向召回 `tool_pitfall` / `tool_method`，每轮报错最多补注入 1 条，不重复已注入条目。
   - 提示以紧凑纯文本注入，标明来源与非权威声明（与当前任务或本地文件冲突时以当前任务为准）。
3. **结果反馈闭环**：注入自动累计 `stats.hits` / `lastHitAt`；报错提示后同轮若再次触发同类工具报错则累计 `stats.conflicts`，达阈值自动熔断降级为 `disabled`。

### 配置与工具

在 `cordis.patch.yml` 中默认开启 `autoExtract: true`、`autoRecall: true`、`errorRecall: true`、`rerank: auto`、`conserve: true`。保留全部 7 个工具：`experience_ping`、`experience_record`、`experience_get`、`experience_search`、`experience_list`、`experience_review`（事后暂停/退役/恢复，仍需 DSH 单次审批）、`experience_delete`（删除已退役记录，仍需审批）。
