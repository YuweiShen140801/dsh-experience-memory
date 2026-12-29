# 自主触发试验

用户只提供任务。验证学习任务中的操作能否触发提取，以及后续任务能否检索、采用经验并改善结果。

## 原生插件验证（当前入口）

从仓库根目录执行 `python3 -B -m unittest experiments.autonomous.tests.test_plugin`。测试将 [PEM](../../plugin/docs/DETAIL.zh.md) 离线安装到独立的 DSH_HOME。Python 只准备工作区和本地模拟模型，提交原始任务并核对请求、存储和跨工作区隔离。插件独立完成提取、召回与注入。结果在 `runs/plugin-*/summary.json`。需要本机回环端口和 DSH 0.4.0-rc.1。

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
