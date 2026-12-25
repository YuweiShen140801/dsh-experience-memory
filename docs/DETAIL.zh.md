![PEM 插件块连接到返回 ping 信号的工具卡片](preview.svg)

## PEM — 流程经验记忆

M1 存储阶段的 Host-only bundle。它将手动记录的经验持久化到 DSH 存储域
（`pem`，版本 `1`，表 `items`）。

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
  （candidate → probation → suspended → retired）。
- `experience_delete` — 经 DSH 单次审批后永久删除 `retired` 经验。

每条记录都包含自动生成的 `itemId`、`version: 1`、`state: candidate`、ISO-8601
时间戳、`createdBy: manual`，以及从调用 Agent 的可信运行时上下文解析出的
workspace id（绝不来自工具参数）。

检索使用加权关键词重叠（when 0.35、title 0.25、content 0.20、preconditions
0.10、expectedEffect 0.10），并做 Unicode 规范化、英文小写与中文 bigram 切分。
`unless` 只随结果返回、不参与打分。仅返回观察期经验，使用前请检查
`when` 与 `unless`，并通过 `experience_get` 读取完整内容。

生命周期状态为 `candidate`、`probation`、`suspended`、`retired`。审核转换
（accept/reject/suspend/restore/retire）与删除均需 DSH 单次审批。审批服务只返回决定，无法据此确认
应答者身份，因此新审核记录的 `reviewedBy` 标为 `dsh_approval`。历史记录保持原样。
如果审批期间记录发生变化，重新读取后再发起审批。删除只清除 PEM 表内的记录。
