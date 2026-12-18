# DBFox Agent Runtime 架构

> 文档类型：架构说明
>
> 状态：当前
>
> 最后核验：2026-11-07
>
> 适用范围：`engine/agent/`、`engine/tools/runtime/` 和 Agent 持久化
>
> 代码边界：`engine/agent/`、`engine/tools/runtime/`、`engine/agent/repositories/`
>
> RunItem、SSE、Snapshot 与前端状态的重构目标只在
> [Canonical RunItem 架构](./agent-runtime-item-protocol.md) 定义，其他文档不得另建兼容协议或 Activity 映射。

## 桌面执行入口

当前桌面由 [Pi AgentSession](../quality/pi-harness.md) 执行。[桌面 Pi 接入](pi-integration.md) 说明当前原生工具、项目权限、会话恢复和扩展边界。以下自有循环、上下文预算、模型配置及收尾逻辑仅描述旧实现。项目授权、事务、证据与产品投影继续由 DBFox 负责。

## 1. 历史架构决定

DBFox Agent 使用自有显式 ReAct Harness，不使用 LangGraph 的 Graph、Thread、State 或 Checkpoint。流程由普通领域对象、持久状态机、Repository 和事件协议表达，因此每个中断、工具结算、事务和产品事件都有明确所有者。

参考 OpenCode 的是 Harness 思想：显式循环、工具物化、事件驱动 UI、可中断输入和持久事实；保留 DBFox 自己的数据分析 Prompt、数据库安全链、Evidence、Artifact 和 Representation Gateway。

## 2. 模块架构

```mermaid
flowchart TB
  API["Agent / Conversation API transaction scripts"] --> ADMISSION["SessionRepository / Input Admission"]
  API --> COORD["SessionCoordinator"]
  COORD --> LOOP["RunLoop"]

  LOOP --> DEF["AgentDefinition / PromptAssembler"]
  LOOP --> CONTEXT["ContextAssembler"]
  LOOP --> MODEL["Model Adapter"]
  LOOP --> COMPLETE["CompletionPolicy"]
  LOOP --> RESPONSE["ResponseComposer"]

  MODEL --> STREAM["TurnStreamAssembler"]
  STREAM --> RECORDER["RunTurnRecorder"]
  RECORDER --> LOOP

  LOOP --> TOOLS["ToolRegistry + Materialization"]
  TOOLS --> POLICY["PolicyGate"]
  POLICY --> APPROVAL["ApprovalRepository"]
  TOOLS --> RUNTIME["Tool Runtime"]
  RUNTIME --> TRANSIENT["TransientToolResult"]
  RUNTIME --> SETTLE["ToolSettlement"]
  SETTLE --> OBS["Durable Observation"]

  OBS --> ART["ArtifactRepository"]
  RESPONSE --> EVIDENCE["EvidenceRepository"]
  RESPONSE --> MEMORY["Session Memory"]

  ADMISSION --> EVENT["Runtime Event Log"]
  LOOP --> EVENT
  ART --> EVENT
  EVIDENCE --> EVENT
  LOOP -. "delta" .-> LIVE["LiveStreamHub"]
  EVENT --> PROJECTION["Conversation Projection"]
  LIVE --> PROJECTION
```

`RunLoop` 只协调 Run 状态机；产品 Registry、Context contributor、Completion policy、
Artifact contract/representation 与 snapshot identity 全部由 Composition Root 显式注入。
`RunTurnRecorder` 独占 Provider message 的 live revision、耐久 flush 和 phase 短事务；
`ToolSettlement` 独占 ToolResult → Artifact → Observation 的原子结算。两者不建立第二套
Run/Event 协议。

`ToolSettlement` 在同一个 metadata 事务中写入 Artifact、Invocation 终态、Observation 和事件。
读取制品来源时核对生产 Invocation 已成功结算。外部系统的动作与本地数据库属于不同的事务边界，
其中断结果继续由原有 reconciliation 合同处理。

## 3. 聚合与状态所有权

| 聚合/实体 | 职责 |
|---|---|
| Session | 输入顺序、消息顺序、事件顺序、当前选中工件、lease 所有权 |
| SessionInput | 一次接纳的用户输入及 delivery mode、幂等键、消费状态 |
| Run | 一次目标的生命周期、预算、focus、取消和终态 |
| Turn | 一次模型决策；冻结 Prompt、Context 和 Tool Materialization |
| ToolInvocation | 一次工具意图、授权输入、执行和结算状态 |
| Observation | 工具执行后的持久摘要和 Artifact 引用 |
| Artifact | 产品交付物描述和关系，不保存任意结果行 |
| Evidence | Answer claim 到 Artifact 的来源绑定 |
| Approval | 高风险 Invocation 的版本化批准决定 |
| Question | 无法从数据解决的业务澄清请求 |

Session 是并发所有者：同一 Session 同时只有一个有效 worker lease；不同 Session 可以并行运行。旧 worker 的提交必须被 lease token 拒绝。

## 4. 输入接纳与调度

```mermaid
sequenceDiagram
  participant UI as UI
  participant API as AgentService
  participant Session as SessionRepository
  participant Coord as SessionCoordinator
  participant Worker as Run Worker

  UI->>API: content + mode + idempotency key + artifact IDs
  API->>Session: atomic admit
  Session->>Session: create Input, Messages, Run, Events
  API-->>UI: stable Session / Run IDs
  Coord->>Session: claim Session lease
  Coord->>Session: promote next admitted input
  Coord->>Worker: execute Run under lease token
```

Delivery mode 语义：

- `queue`：创建后续 Run，不影响当前 Run；
- `steer`：在当前 Run 的 Turn 边界消费，改变后续分析方向；
- `respond`：回答当前 Question，并恢复原 Run；
- `cancel_and_replace`：请求当前 Run 取消，再接纳替代目标。

排队中的未来输入不得进入当前 Run 的 Context。

## 5. 显式 ReAct 循环

```mermaid
flowchart TD
  START["Start or Resume Run"] --> CANCEL{"Cancel requested?"}
  CANCEL -->|"是"| CANCELLED["Commit cancelled terminal state"]
  CANCEL -->|"否"| TURN["Build immutable Turn"]
  TURN --> MODEL["Stream model output"]
  MODEL --> PARTS["Assemble text / public summary / tool calls"]
  PARTS --> CALLS{"Has tool calls?"}
  CALLS -->|"是"| MATERIALIZE["Resolve frozen tool specs"]
  MATERIALIZE --> POLICY["Policy check authorized input"]
  POLICY --> WAIT{"Approval or Question?"}
  WAIT -->|"Approval"| PAUSE_A["Persist waiting_approval"]
  WAIT -->|"Question"| PAUSE_Q["Persist waiting_input"]
  WAIT -->|"No"| EXEC["Execute leaf tools"]
  EXEC --> SETTLE["Settle Invocation + Observation + Artifacts"]
  SETTLE --> COMPLETE["CompletionPolicy"]
  CALLS -->|"否"| COMPLETE
  COMPLETE -->|"continue"| TURN
  COMPLETE -->|"repair"| TURN
  COMPLETE -->|"synthesize"| SYNTH["ResponseComposer"]
  COMPLETE -->|"bounded partial answer"| SYNTH
  COMPLETE -->|"fail"| FAILED["Commit failure"]
  SYNTH --> TERMINAL["Atomic terminal transaction"]
```

Provider 的 finish signal 不是最终完成权。Runtime 继续检查：

- 工具是否全部结算；
- 是否存在可交付的回答正文；
- 当前 Run 若产生了 verified result，数据事实是否引用了真实 Result Artifact；
- 引用和内嵌成果是否来自当前 Run 成功观察且仍可访问的公开 Artifact；
- 预算是否耗尽以及能否交付部分结果。

CompletionPolicy 不读取用户文本关键词，也不先做 chat/schema/analysis 路由。领域完成条件从 immutable Runtime snapshot 取得 constraint/support tuple；Core 只提供 generic semantic-capability 原语，当前 `dbfox.data` 声明 `query_result` 的 citation 与 bounded-partial 规则。约束只能追加 `MISSING`/`VETO` 要求，不能绕过 pending work、citation ownership 或预算。

完成检查读取本次 Run 的全部已结算 Observation。Prompt 和证据账本使用最近的有界投影。
回答提交、完成检查与最终结算共用 Artifact Repository 的来源判定，并各自在读取时检查工件可用性。
结算使用当前 Turn 的回答候选。开始新 Turn 后，早先被拒绝的回答退出交付资格。恢复只从最近
的耐久 Turn 读取候选。最后一个允许的 Turn 仍可正常完成交付，条件是该轮通过已有完成约束。
同一工具在同一已绑定资源范围内的后续成功可修复已知失败，其他操作的成功只为自身提供证据。
未知结果保持未解决。无进展或其他预算边界下，未解决操作只能交付已成功观察且可访问的部分成果，
可用的部分说明由 Terminalizer 从持久事实生成。若冻结的交付要求必须使用结构化引用，且没有合规的回答，
运行停止并保留已确认的成果。
`analysis_review` 是可选的证据覆盖工具，不是完成前置节点。

## 6. Run 状态机

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running: Session lease promotes input
  running --> waiting_approval: policy requests approval
  waiting_approval --> running: approved
  waiting_approval --> running: rejected / expired observation
  running --> waiting_input: business clarification required
  waiting_input --> running: response admitted
  running --> cancelling: cancel requested
  cancelling --> cancelled: worker acknowledges
  running --> completed: terminal transaction
  running --> failed: non-recoverable failure
  completed --> [*]
  failed --> [*]
  cancelled --> [*]
```

waiting 状态是持久实体，不依赖进程内 Promise/Future。批准、拒绝或回答后恢复同一个 Run，而不是创建隐藏的新执行链。预算耗尽但存在可验证工作时，CompletionPolicy 可生成带限制说明的 partial answer；持久 Run 仍以 `completed` 结算，因为 `partial` 是回答质量语义，不是当前 RunStatus。

同一原生调用批次可以产生多个待批请求、多个独立问题，或混合两种交互。问题按唯一 ToolInvocation 关联，不能按整个 Turn 复用另一条提问。单项批准、拒绝、回答或审批过期后，Run 必须继续等待其余未结算的 Approval/Question；全部结算后才恢复执行和模型请求。客户端依据耐久快照续接同一会话的后继 Run，取消前一项不能使排队任务失去事件流。执行前资源重验中的预期拒绝也必须结算为对应调用的失败 Observation，保留冻结版本，不能升级权限或因一项拒绝丢失整批原生输出。已开始执行的操作若无法核对，则保持 unknown，不能误报为明确失败后重放。

## 7. ToolInvocation 状态机

```mermaid
stateDiagram-v2
  [*] --> requested
  requested --> waiting_approval: policy requires approval
  waiting_approval --> authorized: approved canonical input
  waiting_approval --> rejected: denied
  requested --> authorized: policy allows
  authorized --> running: leaf execution starts
  running --> succeeded: observation committed
  running --> failed: known failure committed
  running --> unknown: outcome cannot be proven
  succeeded --> [*]
  failed --> [*]
  rejected --> [*]
  unknown --> [*]
```

恢复策略由工具定义：

- 只读、幂等且可重放的工具可使用原 Invocation ID 重试；
- 有外部副作用且无幂等证明的工具不得自动重放；
- 无法证明结果时结算为 `unknown`，由产品请求用户处理。

## 8. 工具定义与物化

```mermaid
flowchart LR
  TOOLDEF["BaseTool Definition"] --> INPUT["Input Schema"]
  TOOLDEF --> OUTPUT["Output Schema"]
  TOOLDEF --> POLICY["Policy Spec"]
  TOOLDEF --> EXEC["Execution Spec"]
  TOOLDEF --> STATE["State Consumption"]
  TOOLDEF --> SEMANTICS["Observation / Result Semantics"]
  TOOLDEF --> VERSION["Version"]
  VERSION --> MATERIAL["Turn Tool Materialization + Hash"]
  MATERIAL --> PROVIDER["Provider Tool Schema"]
  MATERIAL --> RUNTIME["Authorized Runtime Dispatch"]
```

一个 Turn 使用冻结的工具 schema 和版本 hash。恢复时必须重用同一物化快照，不能静默切换到新实现。

## 9. Context 与分层记忆

```mermaid
flowchart TB
  L4["L4 User Preference"] --> ASSEMBLER["ContextAssembler"]
  L3["L3 Datasource / Workspace Knowledge"] --> ASSEMBLER
  L2["L2 Session Memory"] --> ASSEMBLER
  L1["L1 Run Working Memory"] --> ASSEMBLER
  L0["L0 Current Turn Buffer"] --> ASSEMBLER
  HISTORY["Bounded Session History"] --> ASSEMBLER
  SELECTED["Selected Artifact References"] --> ASSEMBLER
  ASSEMBLER --> SNAPSHOT["Immutable Context Snapshot + Hash"]
```

边界：

- L0 可以短暂包含当前工具结果，Turn 结束后释放；
- L1 保存缺失项、预算、Observation 和 Artifact 引用；
- L2 只保存 datasource generation 匹配的工作集、未解决问题和已验证事实；
- Core 只把 Session Memory 的 `working_set` 与 `evidence_references` 投影进上下文
  （列表有界、总大小上限 4 KiB）；能力私有记忆仍只通过 Context contributor 提供，
  不复制进这个信封；
- L3 按需通过工具读取 Schema、索引和可复用 SQL，不全量注入；
- L4 只保存用户偏好，不保存数据库事实或凭据；
- 所有持久层都禁止结果行和任意敏感单元格副本。

最近的已完成消息只通过 canonical Session History 注入一次。Session Memory
不得再次复制最近问题和回答；需要压缩长历史时，应只概括被预算淘汰的旧消息，
不能与仍在窗口内的原文重复。

压缩策略的当前决定是确定性裁剪 + 证据账本 + 检索工具，不引入 LLM 摘要；
理由、责任边界与重新评估条件见 [上下文压缩决策](./context-compaction-decision.md)。

结构化 Artifact 上下文统一通过 `ArtifactRepository.available_artifact` 证明可用性：用户选中/附带引用、DLC 近期贡献者输入、上一轮结果索引、工具结果引用与计划步骤引用均遵守同一来源和资源版本边界。选中状态不授予执行权限，已完成但没有可用工件的 Run 不宣称有可复用成果。普通对话历史和恢复摘要仍按原预算保留；详见 [上下文可用性验证](../quality/artifact-context-availability-verification.md)。

Agent ToolDispatcher 的 Artifact selector 与最终 Evidence 收尾复用同一可用性证明，并从 RunLoop 注入相同的 Run resource discovery。可读的历史成果仍须满足当前资源版本、同会话、来源已终结及先后顺序；不得仅在工具侧放行，再在持久化回答时删掉已证明的来源引用。

## 10. Artifact、Evidence 与回答

```mermaid
flowchart LR
  SQL["SQL Artifact"] -->|"derived_from"| RESULT["Result Artifact"]
  RESULT -->|"derived_from"| VIZ["Visualization Artifact"]
  RESULT --> EVIDENCE["Evidence claim + answer offsets"]
  EVIDENCE --> ANSWER["Inline citation in Answer"]
  ANSWER --> UI["Message + Evidence + Artifact embed"]
  VIZ --> ANSWER
  RESULT --> GATEWAY["DataFrame Representation"]
  GATEWAY --> DB["Live user database"]
```

ResponseComposer 只接受当前 Run 产生或已被当前 Run 明确观察、且通过范围与可见性校验的 Artifact 引用。
最终事务同时提交 Answer Message、Evidence、Memory delta、Run terminal state 和 terminal Events，避免
“有回答无证据”或“记忆提前写入”。块级 `{{artifact:id}}` 只控制同一 Artifact 的正文投影，不创建新
Message、Event 或 Artifact。

## 11. 事件与实时流

```mermaid
flowchart LR
  DOMAIN["Committed Domain Changes"] --> EVENT["Runtime Event Log"]
  EVENT --> SNAPSHOT["Conversation Snapshot"]
  EVENT --> REPLAY["Cursor Replay"]
  MODEL["In-flight Model / Tool"] -.-> LIVE["LiveStreamHub"]
  SNAPSHOT --> CLIENT["Frontend Reducer"]
  REPLAY --> CLIENT
  LIVE -.-> CLIENT
```

- Event Log 是可恢复的唯一公共事实源；
- LiveStreamHub 只提供低延迟 token、公开 reasoning summary 和工具进度；
- live item 必须有稳定 identity，能够被后续 committed event 合并；
- reconnect 顺序是 snapshot → replay → live；sequence gap 触发 snapshot reload；
- 不使用固定 200ms 数据库轮询作为主流式机制。

## 12. 扩展边界

- 新模型提供商实现统一 Model Adapter，输出规范化 `TurnStreamItem`。
- Provider 协议是显式边界：Run 创建时的 `provider` 元数据选择 `openai-responses`（默认）或
  `openai-chat`；未知值在 Run 初始化时以 `MODEL_PROVIDER_UNSUPPORTED` 失败，不做按地址或
  模型名的隐式回退。工具 schema 由同一冻结物化按 Provider 投影，contract hash 不变。
- 设置页将所选协议用于连接探测、保存和新 Run。既有协议缺省配置继续使用 Responses。
  Chat 的推理续轮载荷仅随同一 Run 的原生历史回传，用户可见内容仍来自回答和公开摘要。
- 新工具通过 Registry 注册完整定义，不向 RunLoop 增加工具名判断。
- 完成判断只读取模型输出、待结算动作、持久 Observation、Artifact 引用和运行预算，不从用户文本推断任务类型。
- 新 Artifact 由所属 DLC 定义 payload、关系、Evidence 定位和前端 View；Core `ArtifactRepository` 只持久化并校验通用 envelope、关系和草稿引用，不按 SQL/Result/Visualization 类型投影，也不保存结果副本。
- 新 Activity 必须来自公共事件映射，定义稳定 ID、状态和用户可理解文案。
- 新恢复能力必须先定义持久状态和事务，再增加实时行为。

Tool ID 是 Registry、Provider 请求/响应、Policy、Invocation、Observation、Evaluation
共同使用的唯一标识，不再区分“内部名”和“模型别名”。ID 必须匹配
`^[A-Za-z0-9_-]{1,64}$`，当前采用清晰的 snake_case（例如
`sql_validate`、`sql_execute_readonly`、`artifact_inspect`）。工具所属领域由
`ToolSpec.group` 显式表达，禁止从名字前缀推断，也禁止在 Provider Adapter
增加名称映射。该约束在工具类定义时校验，因此不合规工具不会进入 Registry。

## 13. RunControl 与预算账本

Run 创建时固定 `RunLimits` 和原始 deadline。恢复后的 worker 继续消费同一预算，不会因重启重新获得完整额度。

| 预算 | 默认值/来源 | 持久消费 | 超限语义 |
|---|---|---|---|
| Turn | 默认 24 | Turn sequence | 有可验证工作则合成受限回答，否则失败 |
| Tool Invocation | 默认 48 | Invocation count | 阻止新工具并进入完成判断 |
| Repair | 默认 4 | `repair_attempt_count` | 不再循环修复 |
| Provider retry | 默认 2 | `provider_retry_count` | 结束 provider 重试 |
| 进程恢复 | 默认 3 | `recovery_count` | `AGENT_RECOVERY_EXHAUSTED`，不再自动恢复 |
| Wall deadline | 默认 900 秒 | Run 创建时间与 deadline | cancel/fail，不接受迟到成功 |
| Token | AgentDefinition 可选 | input/output/total token ledger | 达限停止新 Turn |
| Cost | AgentDefinition 可选 | `consumed_cost_usd` | 无明确价格时 fail closed |

Provider adapter 只负责规范化 stream 和 usage；是否重试、是否还有预算由 RunControl 决定，不能由 SDK 内部不可见重试改变工具调用次数。

进程中断与 Provider 失败使用独立账本：残留 `running` Turn 在恢复时只增加
`recovery_count`，不增加 `provider_retry_count`；恢复次数超限后以稳定错误码终止，
避免崩溃循环耗尽健康 Run 的 Provider 重试额度。

OpenAI SDK 的 HTTP 失败语义集中在 `engine/llm/providers/openai.py`，Agent adapter、连接测试和
模型列表共用固定安全分类。HTTP 402 与已知结构化账单限制不可重试；暂时 429 使用既有
Retry-After 和 Runtime 预算。上游正文不直接展示。诊断页保留该分类原因，不把所有失败归为
参数错误，也不通过切换协议或更换模型来自动重试。

终态由公共 `CompletionDisposition` 表达：`complete` 不允许 limitation；`bounded_partial` 必须携带稳定 limitation code。Turn、Tool、Token、Cost、Deadline、Provider 和 Repair 达限时，Runtime 检查是否已有可交付正文或成功工件；如果当前 Run 产生了 verified result，回答还必须带有效引用。满足才提交受限回答，否则明确失败，不能把“只生成了 SQL”包装成数据结论。

ProgressGuard 在每个继续边界对 Observation、Artifact 和 Plan 的业务事实生成稳定指纹，排除 record ID、执行时间和 latency 等记录抖动。相同指纹连续达到阈值后停止重复尝试；计数写入 Run 工作状态，因此进程恢复不会重置。已有可交付工作时 limitation 为 `NO_PROGRESS`，否则终态为 `AGENT_NO_PROGRESS`。

Approval 拒绝会形成模型可见 Observation。相同 Run、工具名与授权参数 hash 已被拒绝后，不得通过更换 provider call ID 再次申请；只有拒绝之后正式接纳的 steer 输入可以改变该授权上下文。

## 14. Dynamic Task Plan

Task Plan 只用于真正多步骤任务。简单查询可以直接执行，避免为了“看起来像 Agent”生成空洞计划。

```mermaid
stateDiagram-v2
  [*] --> pending
  pending --> in_progress
  in_progress --> completed
  in_progress --> blocked
  pending --> skipped
  blocked --> in_progress
```

Plan 约束：

- 每个 Run 最多一个当前版本 Plan，更新时 version 递增；
- 全部步骤进入终态后 Plan 关闭；相同内容重复更新保持原版本，不新增事件；关闭后再增加或重开步骤返回可修复的工具输入错误，不重开终态 RunItem；
- step ID 在计划调整中保持稳定，不用数组下标表示身份；
- 最多一个 step 为 `in_progress`；
- `evidence_required=true` 的 completed step 必须引用当前 Run 产生的 Artifact；
- `plan_update` 是普通受控工具，Plan 不反向规定 RunLoop 节点顺序；
- `plan.updated` 进入公共事件和 Activity Feed，刷新后由 canonical record 恢复。

## 15. 持久化与恢复语义

### 15.1 Single-writer transaction

Agent Repository 写入前通过 `BEGIN IMMEDIATE` 获取 SQLite writer reservation。读取可变 aggregate、检查 lease/version、修改实体和 append event 都发生在同一短事务。目标数据库访问和 Provider 调用必须位于事务之外。

评测、批处理和管理任务同样遵守该边界：先提交自身 bookkeeping，再调用
Agent；每个 case 结果作为独立事务提交。WAL 与 `busy_timeout` 只负责吸收短暂
竞争，不能补救跨模型调用、网络访问或目标数据库查询持有的长写事务。

### 15.2 进程恢复

Coordinator 启动后扫描可继续 Session，并通过新 lease 取得所有权。残留 `running` Turn 被明确结算为 `MODEL_STREAM_INTERRUPTED`，助手 streaming draft 被清空后重新生成；已 committed 的 Message/Artifact/Event 不回滚。

ToolInvocation 恢复按状态和工具契约决定：

| 状态 | 恢复动作 |
|---|---|
| requested / authorized，工具只读幂等 | 可使用原 Invocation ID 执行 |
| waiting_approval | 等待原 Approval，不重新请求第二条 |
| running 且可证明未产生副作用 | 依据恢复策略重试 |
| running 且副作用结果不可证明 | settle `unknown` |
| succeeded / failed / rejected / unknown | 不重复执行 |

### 15.3 终态事务

最终 Answer Message、Evidence、Session Memory delta、selection suggestion、Run completed 和 terminal events 必须原子提交。ResponseComposer 只接受真实 Artifact ID，不能以 semantic key、标题或前端猜测替代。

## 16. Reference-only Artifact 细则

Result Artifact 允许字段：

```json
{
  "sourceSqlArtifactId": "artifact_sql_xxx",
  "queryFingerprint": "...",
  "resourceVersion": "3",
  "columns": [],
  "rowCount": 1280,
  "returnedRows": 50,
  "latencyMs": 320,
  "executedAt": "...",
  "truncated": true
}
```

禁止字段：`rows`、`previewRows`、Chart `series`、单元格值和重复 `safeSql`。Durable Event payload 会递归拒绝这类结果字段。

DataFrame Representation 重新执行时返回 `live_reexecution`、original/read time、read ID、generation 和 fingerprint。它表达的是“当前数据库视图”，不是历史快照。Evidence 的 `observedAt` 表达回答当时使用的少量事实，两者必须同时存在，不能互相冒充。

Dock 成果标签只保存身份与布局。冷启动时，如果当前投影尚无该成果，通过
`GET /projects/{project_id}/artifacts/{artifact_id}` 读取原有 `Artifact` 信封。Repository 在读取
payload 前核对 Artifact→Run→Session→Project 的耐久归属及 Artifact 的 Session 一致性；不存在、
归属不同或 Project 已删除时均返回 404。不要求 Action Run 所属 Session 成为当前聊天。
客户端继续使用原 `artifactsById` 投影，异步读取受取消、Project 与 generation 检查约束；失败显示
显式重试，不重新导出成果。标签不保存完整信封、领域文档或第二份内容模型，实际结果内容仍走 owner
Representation 的来源、权限与预算校验。该读取没有增加 SDK 符号、数据库迁移或另一条执行链。

## 17. 权限与 Tool capability

工具定义包含 PolicySpec 与 ExecutionSpec。ExecutionSpec 明确 timeout、idempotent、retryable、max retries、concurrency、max output bytes、backend 和 capabilities。

默认批准理由采用已有 `ToolPresentation.title`，避免将 Provider wire name 当作用户操作名称。
风险、目标和决策直接展示，非 SQL 操作的内部编号与完整参数可在详情中核对；历史批准理由保持原记录。
这不改变批准条件、规则顺序或耐久身份。排队 Run 的界面状态先取 `Run.status`，只有运行后才使用
`phase` 展示进度，不能把 queued 推断为模型已经开始响应。

当前 `in_process` backend 允许：

- metadata_read；
- metadata_write；
- filesystem_read；
- network。

`filesystem_write` 与 `subprocess` 必须声明 `isolated_process`。生产 Registry 和 Tool Dispatcher 已提供该 backend；
签名 DLC 还必须在 manifest 中声明覆盖权限。isolated worker 按 frozen owner/package digest/Tool contract
重新物化实现，父进程负责 deadline、取消、输出帧上限和进程树终止。它不是不可信代码 sandbox；没有签名信任、
manifest capability、ResourceRef 或 Approval 中任何一项时仍 fail closed。

Approval 对 canonical input 授权。批准后不能更换 SQL、datasource、generation 或工具版本。拒绝/过期会把 Invocation 结算为 rejected Observation，并让 Agent 继续解释限制或选择更安全方案。

## 18. 事件合同与产品可观察性

Committed event 在 `RUNTIME_EVENT_CONTRACTS` 中声明 schema version 与 category。Event payload 只包含产品实体投影，不包含 Prompt、私有 reasoning、结果行或异常栈。

Activity Feed 的可见过程包括：

- 当前分析目标与动态 Plan；
- 正在检查 Schema 或执行查询；
- Tool succeeded/failed/rejected；
- 等待 Approval/Question；
- 真实 provider reasoning summary（仅在 provider 明确提供时）；
- 中断恢复和修复；
- 关联 Artifact 快捷入口。

私有 chain-of-thought 不展示。Provider 可输出 `reasoning_summary`，但必须是适合用户阅读的简洁摘要，由协议明确标记，不把原始推理 token 当产品内容。
Turn start/finish 本身不生成“已完成分析”之类的推测性 Activity；Run 完成只由
`completed` Turn 中符合完成策略的 assistant message 的 `run.item.completed` 与 terminal Run event 表达。
`phase=final_answer` 是优先提示而非必需字段；`phase=null` 的正常完整文本可以完成，
`phase=commentary`、未结算工具调用和 incomplete/failed/cancelled Turn 均不能完成。任意 Activity 数量也不作为计划进度，
只有 versioned Task Plan 可以展示步骤完成比例。

## 19. 当前验证与开放边界

已验证：Session admission/lease、RunControl、Tool materialization/executor、Approval/Question、Plan、Artifact/Evidence、terminal transaction、event replay/gap、LiveStreamHub、Provider conformance 和前端 Activity/Artifact reducer。

仍需增强但不应伪装为已有：

1. Prompt Injection、crash point、cancel latency、Evidence coverage 和成本质量联合评测；
2. 不可信 DLC 出现前所需的真实 OS sandbox、egress 与资源配额；
3. 多 Provider 产品需求出现后的显式 Provider Route；
4. 远程多租户形态需要的 distributed session/queue/event 架构。
