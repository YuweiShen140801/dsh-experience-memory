![PEM 插件块连接到返回 ping 信号的工具卡片](preview.svg)

## PEM — 流程经验记忆

v0.5.0 适配 DSH 0.4.0-rc.1。在已注册的工作区中，直接提交任务即可。经验由 DSH 的 `pem` 存储域（版本 1、表 `items`）管理。无法确定工作区时跳过自主流程。

### 自主触发

- 提交任务时，插件优先检索同一工作区的观察期经验。若没有合适结果，再考虑有工具证据的自动候选，并标明“未审核，可能错误”。关键词须命中适用条件和至少一个其他字段。最多附加一条，提示 Agent 检查前提、例外和结果。是否采用由 Agent 判断。
- 执行中按调用 ID 配对工具返回，排除 PEM 自身工具。回合即将结束且有成功工具证据时，默认使用本轮模型额外发起至多一次提取请求。输入包括用户任务和筛选、截短后的工具参数与结果。可能产生费用并增加延迟。敏感文本过滤不能保证移除所有秘密。
- 只有正常完成且通过结构、证据校验时才保存，最多一条。未审核候选不会自动转为观察期。审核拒绝、暂停或退役后不再参与自动召回。已进入对话的内容不会因此撤回。

在插件目录的 `cordis.patch.yml` 里，`autoExtract`、`autoRecall`、`allowUnreviewed` 默认均为 true。分别设为 false 可关闭模型提取、关闭自动提示或仅参考已审核的观察期经验。修改后需让 DSH 重新加载配置。处理敏感资料前可关闭提取。

### 工具

- `experience_ping` — 返回插件名称、状态与版本。
- `experience_record` — 将 `strategy`、`pitfall` 或 `workflow` 经验以未验证的
  `candidate` 状态写入，范围限定在当前 workspace。
- `experience_get` — 按 `itemId` 读取一条经验；记录不存在或属于其他
  workspace 时统一返回 `{"found": false}`。
- `experience_search` — 在当前 workspace 内对 `probation` 经验按确定性加权
  关键词匹配排序并返回摘要。
- `experience_list` — 列出当前 workspace 的经验，可按状态与类型筛选、按更新
  时间倒序并分页。
- `experience_review` — 经 DSH 单次审批后推进经验生命周期
  （可接受、拒绝、暂停、恢复或退役）。
- `experience_delete` — 经 DSH 单次审批后永久删除 `retired` 经验。

每条记录都包含自动生成的 `itemId`、`version: 1`、`state: candidate`、ISO-8601
时间戳和从调用 Agent 的可信运行时上下文解析出的
workspace id（绝不来自工具参数）。

手动记录的 `createdBy` 为 `manual`。自动记录为 `automatic`，另保留来源会话、回合和证据调用 ID。

`experience_search` 使用加权关键词重叠（when 0.35、title 0.25、content 0.20、preconditions
0.10、expectedEffect 0.10），并做 Unicode 规范化、英文小写与中文 bigram 切分。
`unless` 只随结果返回、不参与打分。仅返回观察期经验，使用前请检查
`when` 与 `unless`，并通过 `experience_get` 读取完整内容。

生命周期状态为 `candidate`、`probation`、`suspended`、`retired`。审核转换
（accept/reject/suspend/restore/retire）与删除均需 DSH 单次审批。审批服务只返回决定，无法据此确认
应答者身份，因此新审核记录的 `reviewedBy` 标为 `dsh_approval`。历史记录保持原样。
如果审批期间记录发生变化，重新读取后再发起审批。删除只清除 PEM 表内的记录。
