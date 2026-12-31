# 03. PEM v0.8.0 经验数据结构与检索机制设计

## 1. 设计目标

回答核心问题三：**“以后找得到吗？如何保留泛化能力与检索所需的技术/业务特征。”**

设计解决 v0.7.0 暴露的三对根本矛盾：
1. **反泄漏 vs 可检索**：划清“禁止保存的实例私密信息”与“必须保留的可迁移特征”的边界，避免过度抽象造成语义漂白。
2. **领域通用性 vs 领域辨识度**：将检索特征设计为完全领域无关的五维结构（编码、财务、运维、文档/办公统一表达），不偏向编码场景。
3. **跨语种与表达多样性 vs 检索信噪比**：既正视“仅靠原语种提取无法彻底解决跨语言检索”的局限，又避免把 `anchors` 设为强制召回门槛而漏掉“表达不同但语义相同”的任务，同时压降泛化高频词引起的精排误触发。

---

## 2. 通用五维经验检索特征（去编码中心化）

每条经验在保留人类/Agent 可读的程序正文之外，显式维护一组**领域无关的五维结构化检索特征（`features`）**：

| 特征字段 | 语义定义 | 编码场景示例 | 财务/分析场景示例 | 运维/办公场景示例 |
|---|---|---|---|---|
| **`object`** | 操作对象 / 作用主体 | Git 仓库、Svelte 组件、构建配置 | 月度收入报表、应收明细表、库存台账 | 生产数据库、合同审批单 |
| **`action`** | 操作行为 / 核心动作 | 提交代码、依赖打包、接口重构 | 汇总收入、跨表对账、计算净库存 | 切换主备、核对条款 |
| **`condition`** | 适用条件 / 触发情境 | 存在未提交修改、跨包源码引用 | 存在跨月退款、存在作废修订单 | 磁盘只读、跨部门加签 |
| **`anomaly`** | 异常特征 / 问题现象 | `spawn EINVAL`、默认导出缺失 | 汇总金额不一致、口径差异 | 连接超时、权限拒绝 |
| **`environment`** | 环境与口径约束 | Windows / PowerShell、Vite 8 | 特定会计准则、含税口径、某主体财年 | 特定内网代理、合规制度 |

### 2.1 `anchors` 与 `errorSignatures` 的通用化扩展

在五维特征之外，保留两个轻量级辅助索引数组，均严格保持领域通用：

- **`anchors: string[]`**（3–8 条高区分度不变关键词/核心术语）：
  - 编码场景：`["git commit", "git add", "staging", "选择性提交"]`、`["warningFilter", "svelte.config"]`；
  - 财务场景：`["跨月退款", "冲减当月", "收入汇总", "monthly revenue refund"]`；
  - **脱敏边界明确划分**：禁止写入个人路径、单仓库私有文件名/行号、具体业务数值答案（如 `23`、`R308`）、用户/订单 ID 与凭据；**明确允许并鼓励保留通用工具/命令名、标准错误码、公共配置键、通用业务口径术语**。
- **`errorSignatures: string[]`**（主要供 `pitfall`，允许编码报错与业务异常短语）：
  - 归一化后的稳定异常特征，剔除路径与动态 ID，例如 `["spawn EINVAL", "child_process"]`、`["汇总金额不一致", "重复计入修订行"]`、`["File has not been read yet"]`。

---

## 3. PEM v0.8.0 经验数据结构（Schema 规范）

向后兼容 v0.7.0 已有持久化字段（下表为归一化后视图，新增字段在读取旧数据时均可选，缺失证据不得伪造，老记录无需破坏性迁移即可继续读取）：

```ts
interface ExperienceItemV080 {
  // === 1. 身份、作用域与语言 ===
  itemId: string                     // UUID
  version: number                    // 递增版本号
  workspaceId: string                // 强隔离工作区标识（永不退回全局）
  scope: 'workspace' | 'environment' | 'universal'
  language: 'zh' | 'en' | 'mixed'    // 与源任务主语种对齐
  kind: 'strategy' | 'pitfall' | 'workflow' | 'preference'

  // === 2. 程序性正文（面向注入与执行，泛化无实例泄漏） ===
  title: string                      // 简短标题
  when: string                       // 清晰适用条件
  preconditions: string[]            // 前置条件
  unless: string[]                   // 不适用边界与已知例外（merge 时规范化去重，上限 5 条）
  content: string[]                  // 通用可执行步骤
  checks: string[]                   // 通用独立核对方式
  expectedEffect: string             // basis：明确区分可见已证实部分与未知部分

  // === 3. 通用检索表征层 ===
  features: {
    object: string[]                 // 操作对象
    action: string[]                 // 操作行为
    condition: string[]              // 适用条件特征
    anomaly: string[]                // 异常/问题特征
    environment: string[]            // 环境/口径约束
  }
  anchors: string[]                  // 3–8 个高区分度通用锚点（软加分，非硬门槛）
  errorSignatures: string[]          // 归一化异常签名（供 on_error 高精度匹配）

  // === 4. 可信度、证据角色绑定与生命周期（对齐 02 文档） ===
  state: 'candidate' | 'probation' | 'suspended' | 'retired' // 兼容事后人工治理
  trustLevel: 'observe' | 'active' | 'disabled'
  verificationLevel: 'V1_action_only' | 'V2_observed_failure' | 'V2_user_normative' | 'V3_verified'
  origin: 'tool_method' | 'tool_pitfall' | 'user_feedback' | 'discovery_rule' | 'hypothesis' | 'manual' | 'reviewed'
  learningSignal: 'friction' | 'correction' | 'discovery' | 'strategy_gain' | 'audit_probe' | 'manual'
  policy: string                     // e.g. 'v0.8'
  evidenceBindings: {
    contextRefs: string[]
    actionRefs: string[]
    verificationRefs: string[]
    failureRefs: string[]
    normativeRefs: string[]
    failureQuote?: string            // 软失败/u1 报错的精确原文摘录
    evidenceCalls?: string[]
    hasTruncatedRef: boolean
    hasImplicitStatusRef: boolean
  }
  supersedes?: string[]
  supersededBy?: string
  promotionHistory: Array<{
    from: 'observe' | 'active' | 'disabled'
    to: 'observe' | 'active' | 'disabled'
    verifierType: 'V-Check' | 'V-Recovery' | 'V-UserConfirm' | 'V-CrossTask' | 'credible_conflict' | 'refuted' | 'ttl_decay' | 'manual_review'
    reason: string
    sourceSession?: string
    sourceTurn?: number
    eventId: string
    itemVersion: number
    evidenceRefs: string[]
    attributionScore?: number
    at: string // 晋升时即 promotedAt
  }>

  // === 5. 四阶段利用追踪统计（直接服务问题四，对齐 04 文档） ===
  stats: {
    recalledCount: number            // 粗排进入 Top-K 候选次数
    injectedCount: number            // 经精排/门控真正注入主上下文次数
    adoptedCount: number             // 可观测到主 Agent 采纳遵循次数
    ignoredCount: number             // 已注入但可观测到未采纳次数
    outcomeVerifiedSuccess: number   // 采纳后获得独立验证成功次数
    outcomeCredibleConflict: number  // 通过三重门禁的可信冲突次数
    outcomeBoundaryMismatch: number  // 暴露新例外触发边界收缩次数
    outcomeUnknown: number           // 采纳但无独立结果验证次数
    lastRecalledAt?: string
    lastInjectedAt?: string
    lastAdoptedAt?: string
    lastValidatedAt?: string
    lastConflictAt?: string
    // 兼容 v0.7 字段映射：保留旧 hits / conflicts，旧计数不反推可信冲突或采用
  }

  // === 6. 审计元数据 ===
  createdBy: 'manual' | 'automatic'
  createdAt: string
  updatedAt: string
  sourceSession?: string
  sourceTurn?: number
  reviewHistory: ReviewHistoryEntry[]
}
```

---

## 4. 多通道自主检索机制

### 4.1 正视并分层应对跨语言与表达差异问题

明确承认：**仅靠“按原语种提取”只能修复同语种任务（如全英文任务查全英文经验），无法彻底解决跨语言检索（如中文提问匹配英文经验，或英文命令/报错匹配中文经验）**；同时，**完全不同的措辞可能表达同一业务语义**（如“月底退货冲红” vs “跨月退款汇总口径”）。

因此 v0.8.0 采用**三层互补、可插拔的检索架构**，并将 `anchors` 严格定位为**软加分项而非强制召回门槛**：

1. **层 1：原语种对齐 + 局部双语/同义锚点**
   - 正文（`title`/`when`/`content`/`checks`）使用源任务主语种；
   - `anchors` 在保持精炼（≤8 条）的前提下，允许对核心概念保留**原文专有术语 + 紧凑目标语言等价词**（例如中文环境保留 `git commit`、`EINVAL`，英文环境可保留核心标准化业务词），不依赖全局手工领域词表。
2. **层 2：多字段稀疏粗排 + 锚点软加分（无 Embedding 依赖时的默认基线）**
   - 仅检索 `workspaceId` 匹配且 `effectiveTrustLevel === 'active'` 的条目（提取侧合并查重可 `includeObserve: true`）；
   - **字段权重分配**（`unless` 永不正向加分）：
     - `pre_task` 时机：`when (0.30)`、`features.object+action+condition+environment (0.25)`、`title (0.20)`、`content (0.15)`、`expectedEffect (0.10)`；
     - `on_error` 时机：`errorSignatures + features.anomaly (0.45)`、`when (0.20)`、`features.object+environment (0.15)`、`title (0.10)`、`content (0.10)`。
   - **锚点软加分（Soft Boost，绝非 Hard Filter）**：
     - 若查询命中任意 `anchors` 或 `errorSignatures`，给予额外加权加分 `score_final = score_bm25 + w_anchor * anchorMatchScore`；
     - **未命中 `anchors` 的候选绝不被硬过滤**——只要在 `when`/`features`/`title` 上取得足够高的 BM25 或语义相似度，依然可以进入 Top-K 候选池，避免漏掉“措辞不同但语义等价”的任务。
3. **层 3：可插拔稠密语义召回接口（`DenseRetriever` 混合 RRF 融合，应对真正跨语言与同义改写）**
   - 架构预留标准化本地/宿主向量检索接口：
     ```ts
     interface DenseRetriever {
       embed(texts: string[]): Promise<number[][]> // 可接本地多语言小模型或宿主向量服务
     }
     ```
   - 当 `DenseRetriever` 可用时，与稀疏 BM25 通过 Reciprocal Rank Fusion（RRF）融合取 Top-K（默认 K=4），真正打通中英跨语种与同义改写召回；
   - 当 `DenseRetriever` 未启用（纯稀疏模式）时，如实记录运行模式为 `sparse_only`，并在评估报告中单独标注跨语种无共享词场景的理论召回边界。

### 4.2 双时机查询构造与粗排信噪比门控（解决无关题空跑精排）

针对 v0.7.0 在小库（2 条记录）8/8 误触发精排、大库（71 条记录）84.7% 中文查询误触发精排的痛点，建立两项确定性门控：

1. **`on_error` 查询去噪**：
   - 主查询仅由 **`toolName + 归一化报错输出（前 800 字符）`** 构成；原始用户提问 `trace.query` 仅作为极低权重上下文（或仅在报错文本极短时补充前 120 字符），彻底消除 v0.7.0 中因拼接用户提问通用词（如“需要/引用”）导致无关经验误召回的缺陷。
   - 优先检索 `pitfall`、`strategy` 与 `workflow`（按 `ON_ERROR_ORIGINS`）。
2. **进入语义精排（`pem-rerank`）前的特异性门槛（Specificity Gate）**：
   - 禁止“只要 BM25 `score > 0`（例如仅撞上 1 个高通用词如‘当前/目录/文件/需要/运行’）就阻塞首步发起 LLM 精排”。
   - 候选集需满足**至少一条**特异性条件才触发 `pem-rerank`：
     - (a) 命中至少 1 个高区分度 `anchor` 或 `errorSignature`；
     - (b) 在 `when`/`title`/`features` 中命中至少 **2 个非泛化独立词项** 且归一化 BM25 分数 ≥ `minCoarseScore`（对小库 `N < 10` 自动使用长度与词项覆盖率保底，防止小样本 IDF 坍缩）；
     - (c) 若启用了 `DenseRetriever`，余弦相似度 ≥ `minDenseSim`。
   - **冲突与拒绝动态降权**：对存在未解决冲突或历史“高粗排命中但屡被精排拒绝（低 `injectedCount / recalledCount`）”的过宽条目，在粗排打分中施加温和衰减系数，抑制“万金油”条目霸屏。

### 4.3 语义精排与紧凑注入契约

- **`rerank: 'auto'`（默认）**：对通过特异性门槛的 Top-4 候选发起轻量语义适用性判定（使用非推理或低推理预算 + 严格 JSON 输出），重点核对三点：(1) `when` 与五维 `features` 是否真匹配当前任务；(2) 是否触发 `unless` 例外；(3) 是否能真正改变本轮行动而非重复常识。超时或出错直接跳过，永不阻断主任务。
- **单次至多注入 1 条**：`pre_task` 至多 1 条，`on_error` 至多 1 条且不与已注入重复；延续非权威紧凑纯文本格式，明确标注来源类型、适用条件、例外与核对项，要求冲突时以当前任务与本地事实为准。
