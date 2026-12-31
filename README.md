# PEM · 程序经验记忆

**正式插件已升级至 v0.9.1，供其他任务测试。** 微观分段、宏观 `workflow` 提取与双时机上下文预算召回均已取消固定条数上限，保留 DSH 失败尾标识别与脱敏持久化诊断日志（`<DSH_HOME>/logs/pem-diagnostics.jsonl`）。AppWorld 批测、v0.8.0 离线原型及历史语义试评仍暂停。

目标是让用户只需提出任务。Agent 能在工作中发现可复用的做法，在下一次需要时找到它，判断是否适用，并用执行结果验证。

**PEM v0.9.1 已在插件内部实现免事前审批的双层自主记忆闭环**。在已注册的 DSH 工作区内，插件同时通过微观工具分段与跨轮宏观骨架提取战术经验与项目级 `workflow`（支持 `skip`/`add`/`merge`/`supersede` 与按需翻页），在任务前与工具报错后以 BM25 粗排加多选语义精排按上下文预算自动注入，并以冲突熔断和过期衰减治理记忆库。日常使用无需运行 Python。

[分层门控与定级策略](plugin/autonomous/policy.js)不依赖回答措辞正则。工具验证方法、工具报错教训、用户纠错偏好与手动录入默认免审激活；纯文本假设、复述与纯截断证据静默留作 `observe`。每轮和会话均无固定经验条数限制。分段和分页可能增加等待时间与调用次数。提取与精排均调用当前模型，可能产生费用。适配 DSH 0.4.0-rc.1。

| 位置 | 用途 |
|---|---|
| [plugin/](plugin/docs/DETAIL.zh.md) | 安装入口、工具和配置说明 |
| [plugin/autonomous/](plugin/autonomous/index.js) | 事件监听、经验提取、召回与上下文注入 |
| [experiments/autonomous/](experiments/autonomous/README.md) | 隔离实验、历史基线与离线验证入口 |
| [v0.8.0 离线原型](experiments/autonomous/v080/README.md) | 触发、证据验证与生命周期设计，尚未合入正式插件 |

继续开发先看 [当前进度](STATUS.md) 和 [设计决策](DECISIONS.md)。

## 本地检查

在仓库根目录执行。第一条只需要 Node.js，第二条还需要 Python、指定版本的 DSH 和本机回环端口。两者均不调用付费模型。

```sh
npm --prefix plugin test
python3 -B -m unittest discover -s experiments/autonomous/tests -v
```

安装插件的 peer 依赖后，可用 `npm --prefix plugin run test:integration` 验证工具。macOS 也可直接复用 Desktop 自带依赖。

```sh
ELECTRON_RUN_AS_NODE=1 "/Applications/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness" \
  --import ./plugin/integration/desktop-peers.mjs plugin/integration/tools.test.js
```

[当前进度](STATUS.md) · [设计决策](DECISIONS.md) · [开发约定](AGENTS.md)
