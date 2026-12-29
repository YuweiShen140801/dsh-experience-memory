# PEM · 程序经验记忆

目标是让用户只需提出任务。Agent 能在工作中发现可复用的做法，在下一次需要时找到它，判断是否适用，并用执行结果验证。

**PEM v0.5.0 已在插件内部实现自主触发**。在已注册的 DSH 工作区内，插件在任务开始时自动检索，在执行过程中收集工具证据，在回合收尾时调用当前模型提取，正常结束后保存。日常使用无需运行 Python。

默认允许参考有证据的未审核自动候选，并附上明确标记。提取会把筛选后的任务和工具信息发送给当前模型，每个符合条件的回合最多额外发起一次提取请求，可能产生费用。适配 DSH 0.4.0-rc.1。

| 位置 | 用途 |
|---|---|
| [plugin/](plugin/docs/DETAIL.zh.md) | 安装入口、工具和配置说明 |
| [plugin/autonomous/](plugin/autonomous/index.js) | 事件监听、经验提取、召回与上下文注入 |
| [experiments/autonomous/](experiments/autonomous/README.md) | 隔离测试、模拟模型和早期原型 |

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
