# DBFox 功能和代码索引

> 文档类型：代码索引
>
> 状态：当前
>
> 最后核验：2026-11-18
>
> 适用范围：启动、Agent Core、Capability DLC、Workbench、工具、事件、取消和恢复链路
>
> 配套总览：[当前系统架构](./system-overview.md)
>
> 边界治理：[DBFox Core Kernel 宪章](./core-kernel-constitution.md)

Host 电脑能力的所有权与交互见[电脑操作与受控浏览器](./computer-use.md)，
源码、模型、桌面和 Frozen 分层结果见[电脑工作台验收](../quality/computer-workbench-verification.md)。

当前计划的模型上下文与最终事务约束见[连续执行上下文](./agent-context-continuity.md)：
`PlanRepository.current` → `ContextSnapshot.task_plan` → Prompt / CompletionPolicy →
`Terminalizer` / Plan owner。它复用同一 `agent_task_plans`，不以模型结束信号自动跳过未执行步骤。

通用成果路径见[项目、对话与 Dock](./workbench-content.md)：Workspace 文件 / Artifact →
`FileContent` → Markdown / 源码 / 原生 HTML；页面反馈经用户确认进入同一工作台草稿。
Electron `htmlPreview.ts` 只保存临时显示缓冲，`browserWorkbench.ts` 管原生网页与历史；
`workbench_open_url` 沿用既有 Tool Runtime 与单次展示回执，不产生新的 Agent 或 Artifact 状态。
`workbench_open_project_file` 通过同一 Tool Runtime 按当前 Run 的授权绑定目录，并将目标写入会话 Dock。直接打开项目 HTML 默认展示源码。[项目文件工作面](./workbench-content.md#项目文件工作面)

旧 Ecommerce 比较工具退出产品装配，已持久化的对比报告按原类型在成果工作面只读打开，
来源由现有权限和导航合同处理。 [历史报告和经营口径](./ecommerce-workspace.md) · [验证记录](../quality/ecommerce-verification.md)

结构化答案走 `AnswerSubmission` → `SubmitAnswerCommand` → 同一 Invocation / Observation →
`RunRepository.submitted_answer_for_turn` → 原有 Completion / Terminalizer / Evidence → 正文引用
和 Dock。模型不生成可信 Evidence，也不通过提交函数批准自身成功。

用户任务的可选 `AnswerRequirements` 走 Conversation Input API → 原有 `Run.request_json` →
Context / Prompt → CompletionPolicy → Terminalizer 最终事务。桌面新任务默认要求在观察到
公开工件后提交结构化引用；旧任务、普通无来源解释和已有 DLC 约束的语义保留。

Workbench 导出后打开正式 Artifact 的调用链见[DLC 工件导航](./dlc-artifact-navigation.md)：
`sdk/frontend` → `extensionHost` → 现有 Session/Run Artifact repository → `conversationStore`
→ Artifact Dock。导航只读取和校验持久身份，不产生新的 Run 或导出写入；门禁见
[Host 验证记录](../quality/dlc-artifact-navigation-validation.md)。

## 1. 分析范围

对话表格附件链路为 `useAttachmentInput` → 原生一次性文件授权 →
`engine/api/attachments.py` / `engine/attachments.py` → 持久 Input reference →
`runtime_composition.discover_run_resources` → Data 工作簿或表格文件检视与准备 →
既有 `sql_validate/sql_execute_readonly` → Artifact / Representation。
输入框与历史消息经 `attachmentDock.ts` 打开 Data 的 `workbook.js` 或 `tabular-file.js`，
通过 session Operation 预览已授权的原始附件。 [当前表格文件合同](data-sql-results.md#对话中的表格文件) · [工作簿实现记录](../archive/reviews/conversation-attachments-implementation.md)

发布核对用例在同一个生产 Run 中组合数据库、项目文件和会话附件，经 `submit_answer` 持久化证据。SQLite 变体用于本地确定性回归，MySQL 变体复用 `agent-evaluation.yml` 的隔离数据库。验证包含历史结论、当前重查结果与会话附件副本的生命周期。[跨来源回归](../../verification/tests/system/test_cross_source_release_review.py)

本文从“入口 → 领域状态 → 副作用 → 持久化 → 产品反馈”的角度描述当前模块和完整执行管线。它不再描述已删除的 LangGraph、Graph node、checkpoint SQLite、旧 `agent_runtime` 或前端 RunTrace。

每条管线都回答六个问题：

1. 谁触发；
2. 哪个模块拥有状态；
3. 哪些输入被信任或重新校验；
4. 哪些副作用发生；
5. 失败、取消和重放如何结算；
6. 用户最终看到什么。

## 2. 模块总图

产品装配根把 Data、Workspace 和 Visualization 提交给统一的贡献注册。独立兼容验证环境可以显式装配签名扩展。Core Kernel 继续拥有 Agent 运行、权限与持久化语义，业务规则由各能力模块维护。

```mermaid
flowchart TB
    HOST["Electron Host"] --> UI["React App Shell"]
    UI --> CONV["Conversation Product Layer"]
    UI --> WORK["Host-owned Workbench Slots"]
    CONV --> CLIENT["Typed API + Stream Client"]
    WORK --> CLIENT
    CLIENT --> API["FastAPI + Security Middleware"]

    API --> CAP["Capability contributions"]
    API --> AGENT["SessionCoordinator / RunLoop"]
    API --> OPS["Backup / Diagnostics / Eval"]

    AGENT --> TOOL["Tool Registry / Policy / Executor"]
    AGENT --> REPO["Agent Repositories"]
    CAP --> DATA["dbfox.data"]
    CAP --> WORKSPACE["dbfox.workspace"]
    CAP --> VIS["dbfox.visualization"]
    CAP --> DLC["Optional signed extensions"]
    TOOL --> CAP
    REPO --> META[("SQLite Metadata")]
    CAP --> DLCSTATE[("Capability-owned SQLite")]
    OPS --> META
```

## 3. 模块职责矩阵

| 模块 | 主要职责 | 主要输入 | 主要输出 | 权威状态 | 禁止承担 |
|---|---|---|---|---|---|
| Electron Host | sidecar 生命周期、端口/token、窗口与外部导航；解析安全的 `DBFOX_ENGINE_FATAL` 启动诊断 | 安装资源、运行参数 | Engine status/config/failure fingerprint | 进程状态 | Agent 业务状态、向 UI 暴露原始 stderr |
| App Shell | `activeProjectId`/per-project `projectShell`、Workspace 路由、主题、命令与全局错误边界；Dock view composition 归 `features/dock`，真实 Project list/create 经 `projectsApi`/`useProjectState` | UI command | tab/workspace | UI Store + Project API 投影 | 推断后端终态 |
| Conversation Product | Message、Activity、Approval、Question、Artifact Dock | snapshot/events/live | 用户可理解过程 | 后端投影的前端缓存 | 原始调试 trace、结果历史 |
| Typed API Client | token、错误映射、AbortSignal、SSE | request DTO | response/event DTO | 无 | 静默 fallback、业务重试 |
| API Middleware | loopback 安全、输入限制、错误边界 | HTTP | 安全 response | 无 | 返回秘密/异常原文 |
| 内置 Data | ConnectionProfile/DatabaseResource、Catalog、SQL safety/execution、Result view、Backup | typed operation + frozen ResourceRef | Data resources/artifacts/views | `dbfox.data/state.sqlite3` + vault refs | 向 Core 泄露 SQL/连接领域状态 |
| 内置 Workspace | workspace binding、路径 containment、file read/write/edit/grep | Project binding + frozen `dbfox.workspace.root` | file/patch artifacts、dock views | `dbfox.workspace/state.sqlite3` + 用户绑定目录 | 把 workspace root 写回 Project |
| 内置 Visualization | 将有界数据表示呈现为图表和分析视图 | 经过授权的 Representation | Visualization Artifact 和视图 | Artifact Repository 与来源引用 | 另存完整源结果集 |
| [本机开发执行](local-development-execution.md) | Windows 进程树监督、stdin、增量日志与执行证据 | 已批准的 Tool Invocation + Workspace 绑定代次 | Job、执行 Artifact、Dock 日志与停止 | Sidecar 元数据 SQLite + 当前进程句柄 | 重放非幂等启动、把目录边界当作系统隔离 |
| [本地模型](local-model.md) | Ollama 安装、模型选择和推理生命周期 | 私有本机配置 + Run 模型摘要 | Responses 流和本地模型状态 | Sidecar + 模型存储盘 | 从本地模式自动回退云端、由 Renderer 选择本机运行端口 |
| [电脑与浏览器](computer-use.md) | 对话共享、窗口/页面观察、逐次操作、停止与证据 | 目标授权 + 最新观察 + 正式 Approval | 图像/节点、操作和观察 Artifact、电脑 Dock | 既有 SQLite 授权 + Sidecar UIA/Playwright 句柄 | 第二套 RunLoop、审批、个人浏览器接管、把 Job 当安全沙箱 |
| Extension Runtime / Public SDK | 签名包校验、装载、贡献快照、Host 注册入口、API v2 与前端注入合同 | manifest + verified package + public contribution | owner-bound Tool/Resource/View contributions | installed registry + frozen runtime snapshot | 领域规则、跨 DLC 私有调用、第二套 Loop |
| Session Core | input admission、sequence、lease、event | user command | stable IDs/snapshot | canonical tables | 内存 queue 作为事实源 |
| ReAct Harness | Turn、model、tool、completion、response | admitted Run | answer/artifacts/evidence | Run/Turn records | 固定 graph、第二 checkpoint |
| Tool Runtime | owner-aware `ToolKey` 注册、provider wire 物化、授权、有界执行、结算 | tool call | transient result/observation | Invocation/Observation | 任意函数反射调用、跨 DLC 私有 Resource handle |
| Artifact/Evidence | 工件关系、来源、citation；open string type + `schema_version` | tool/response | reference-only products | canonical records | 结果集副本 |
| Event/Live | replay、notification、前端归并 | domain change/token | event/live item | Event Log；live 无持久权威 | 用 live 代替提交 |
| Security Audit | 结构化安全动作、保留和导出 | approval/cancel/export | redacted records | SecurityAuditRecord | secret/result rows |
| Capability Backup/Restore | 由资源 owner 执行备份、校验、隔离恢复和 generation fence | ResourceRef + operation input | owner-specific state/artifact | DLC state + private files | 让 Core 解析业务 dump |
| Verification System | 独立 tests/testkit 与 Core/Capability/Composition Bench | 生产公开边界 + fixtures | score/build evidence | `verification/` + test artifacts | 被产品导入、复制 RunLoop、万能 scorer、把 smoke 当完整验收 |

## 4. 模块详细设计

### 4.1 Electron Host 与 Engine Startup Gate

入口是 TypeScript Electron Main。它先取得 Electron single-instance lock，再校验打包 sidecar manifest/hash、启动隐藏子进程、等待健康状态并通过 preload 向 Renderer 提供动态 port/token。开发启动器通过 Node IPC 等待 primary ownership，只有 primary 才以 Vite JavaScript API 持有 strict 5173 server；secondary 只恢复和聚焦旧窗口。前端 `EngineStartupGate` 展示正常产品加载、失败原因、重试与诊断日志入口。

状态边界：

- Electron Main 拥有 sidecar process handle 和 startup state；
- 开发启动器拥有 Vite server，Electron Main 通过 IPC gate 决定何时创建窗口并启动 Sidecar；
- Python `/health` 只证明引擎已完成初始化；
- React 在 ready 前不发送业务请求；
- Web 开发模式不伪造 Electron 生命周期，只连接开发引擎。

主要失败：Renderer port ownership 失败、sidecar 缺失、metadata migration 失败、System DLC bootstrap 失败、凭据库不可用、旧进程锁定安装文件。Python 启动失败以 `DBFOX_ENGINE_FATAL {stage, code, fingerprint}` 输出不含异常原文的安全结构；DLC 错误使用稳定 `DBFOX_DLC_*` code，Electron 将完整 stderr 留在 private diagnostics，只向 UI 投影稳定 code/stage/fingerprint。窗口关闭、Ctrl+C 和开发父进程断开都进入同一 `app.quit → before-quit → EngineSupervisor.stop → marker clear` barrier；Electron 退出后启动器才关闭 Vite。

### 4.2 App Shell 与 Workspace

App Shell 组织文件夹项目与对话、固定 Main Surface、Dock registry、命令面板和设置。左侧只展示项目与对话；项目右键/更多菜单通过 Connector 打开右侧工作台。Host 的 `ProjectWorkbench` 只提供统一 chrome，文件树/内容、数据库列表/表详情/连接配置和其他领域工作台由已激活 DLC 贡献。

`mainSurfaceByProject` 是活动 Conversation 的唯一事实源。Workbench 以 Conversation 或 new-conversation draft 的稳定 scope 隔离 Tabs、引用和 DLC view state。Frontend activation 保留 epoch/generation fence、owner namespace admission、deactivate 与失效 Tab 清理。`WorkspaceDock` 支持预览替换、固定、overflow、全屏、折叠；只保存 identity/layout，不保存文件或表内容。

设置中的 `DlcCenter` 直接展示扩展生命周期投影：启用开关绑定 desired state，状态徽标来自真实运行状态；版本、权限和指纹由名称按钮展开。搜索与展开仅为组件内展示状态。Dock 标签由 Radix 管理方向键和关联，关闭当前标签的按钮在 tablist 外，可关闭标签另支持 Delete 与原有焦点恢复。对话成果复用 `ReferenceCard`，名称打开同一 Artifact 的 Dock，独立按钮控制 inline 预览；来源/证据选择合同不因信息收敛而删除。实现与验证见[界面调研记录](../quality/interface-refresh-20261107.md)。

通用功能图形由固定提交的 Phosphor SVG 构建为带内容 hash 的本地 sprite，Core 的 `components/icons`
与 DLC 的 `host.ui.Icon` 共用；文件类型和品牌标志保持独立的标准资产。UI 默认 15px、Agent 正文
16px，已有合法偏好保持原值。Dock 初始请求采用剩余舞台 38% 与 preferredWidth 的较小值，
用户拖动尺寸优先，最小宽度约束仍由 react-resizable-panels 执行。菜单/弹窗材质、阴影和动效
只由共享 token 定义，减少透明度和高对比度使用实色。详见 [Apple HIG 工作台](../quality/apple-hig-workbench-20261107.md)；早期证据见[全局设计实施记录](../archive/reviews/global-design-20261107.md)。

`TitleBar` 同步注册/清理 preload 窗口订阅，初始异步读取不能覆盖已到达的新事件。Electron
`appProtocol.parseAppUrl` 将 SVG fragment 视作客户端选择器，不参与磁盘路径；来源、路径包含性、
查询、大小和 CSP 约束不变。此规则也由真实 Electron 的原生 SVG 渲染检查覆盖。

- `ProjectCreateForm` 打开 native canonical folder，以文件夹名创建/复用项目。opaque idempotency key 防止重复项目；路径仍只归 Workspace binding。不同路径可有相同项目名，迁移仅放开 name 唯一约束。
- `dlcs/dbfox.workspace/frontend/index.js` 通过原有 `binding.get/create`、`files.list/read` 操作提供文件树与只读内容；有界目录/文本与 containment 校验保持在 owner 后端。过大目录明确显示部分结果，嵌套 lazy ancestors 用 Host Tree 加载。
- Workspace 文件成果通过 owner 的 `backend/representation.py` 校验冻结来源、绑定版本和 hash 后分页读取，复用 Host FileContent；`file_search` 空 query 浏览一层、非空 query 递归查找，与 grep 共用目录项总量预算。
- Tool、文件 operation 和 Representation 共用 `file_read_output`，offset/limit 按 Unicode 字符计，返回 next_offset；`file_edit@3` 在统一 LF/CRLF 文档中按文档约定匹配并保留换行，混合/仅 CR 文件按字面处理；raw hash、唯一性及写前冲突校验不变。
- Workspace 的绑定目录是文件、搜索与命令共用的路径基准。目录参数留空或使用 `.` 指向项目根，返回的文件路径可直接用于后续操作。名称搜索的 `path_prefix` 选择目录，内容搜索也接受单个文件。路径拒绝由 owner 返回可修正的原因，Tool Observation 与文件操作 API 共用该反馈。目录解析复用 Python 的规范路径与包含关系校验，搜索作用域的设计参考 VS Code 的项目目录约束。[Python pathlib](https://docs.python.org/3.12/library/pathlib.html#pathlib.Path.resolve) · [VS Code RelativePattern](https://code.visualstudio.com/api/references/vscode-api#RelativePattern)
- Workspace 写入前置条件统一在 `WorkspaceService`；无 hash 只能新建，覆盖在暂存完成后校验 hash，工具与 public operation 共用固定冲突，后者返回 409。Dock 直接使用规范 target，显式刷新目录与当前文件，并取消旧读取；分页冲突不拼接新版本。验证见 `test_workspace_mutation_safety.py`、`test_dbfox_workspace_dlc_package.py` 与 `dbfoxWorkspaceFixture.test.ts`。
- `components/resources/ReferenceCard` / `ResourceIcon` 统一消息、输入框和结果引用；`FileContent` 复用 CodeMirror 官方 grammar 与已有 Markdown renderer，支持预览/源码/分栏。
- `features/resources/openWorkbenchReference` 优先回到当前 scope 内唯一可见的对象页签，新建页签时使用 `DockViewContribution.objectKinds`。附件和工件沿用各自的导航入口。
- 项目文件通过 `openWorkbenchDockTab` 将文件树与引用导航接入 `engine/api/workbench.py` 的会话 Dock 命令。资源目标归 `DockSurfaceRepository`，Workspace 用绑定版本校验每次分页读取。会话切换、关闭后恢复和目录重绑的回归见 `workspaceStore.test.ts` 与 `test_agent_dock.py`。[项目文件工作面](./workbench-content.md#项目文件工作面)
- 项目文件编辑在 Workspace 的 `ProjectFileEditor` 管理内存草稿，保存重用 `files.write`，由 `WorkspaceService` 按文件哈希和目录绑定版本校验。前端冲突及草稿恢复见 `dbfoxWorkspaceFixture.test.ts`。[编辑项目文件](./workbench-content.md#编辑项目文件)
- `workbenchInput` 按 Dock 的可见页签规则捕获对象身份或同会话工件，显式引用优先，重试保留原快照。子对象选区由各 DLC 经 `onAsk` 交付，后端校验授权。Agent 工件打开和回执见[工作台工件导航](./dlc-artifact-navigation.md#agent-打开工件)。
- `dlcs/dbfox_data/frontend/index.js` 在 Dock 内组合数据库树、表结构、数据样例和内嵌连接配置，复用既有 owner operations 与凭据边界。

完整交互与复用决策见 [前端架构 §3](./frontend.md#3-工作区组件关系)。回归入口：`workspaceStore.test.ts`、`openWorkbenchReference.test.ts`、`Tree.test.tsx`、`FileContent.test.tsx`、Project/Composer/Dock 测试，以及 `test_projects_api.py` / `test_folder_project_migration.py`。

### 4.3 Conversation Product Layer

Conversation Workspace 将同一 Session 投影为：

- MessageList/AgentTimeline：按 canonical 顺序呈现用户消息、公开进展、折叠工作记录与丰富的最终回答；
- ApprovalCard/AgentQuestion：当前等待项集中在输入上方，正文保留跳转入口；
- MarkdownContent/ArtifactSources：逐处 Evidence 引用与通用来源集合；
- Artifact Dock：按 Artifact ID 读取 owner 视图，引用导航额外携带可选 Evidence ID；不保存内容副本，也不暗改下一轮输入。

Activity Feed 只使用公共 summary，不暴露 Provider 私有 reasoning。动态 Plan 以步骤状态显示，但不会强迫所有简单任务生成计划。

输入回执复用 SessionInput 的现有状态，通过原用户 RunItem 的 revision 和事件发布；停止、断线与真实终态分别反馈。交互、所有权和兼容性见[Agent 对话合同](../specs/agent-conversation-flow.md)，验证见[实施记录](../quality/agent-conversation-flow-verification.md)。

### 4.4 API Client 与 Reducer

API Client 统一发送 local token、解析固定错误结构并向可取消请求传递 AbortSignal。Conversation stream 使用 event parser；网络重连由 DBFox cursor/snapshot 规则负责，不交给库猜测业务恢复。

Reducer 以 entity ID、event sequence、live revision 和 correlation 幂等更新。任何 sequence gap 都不能靠“继续追加”修补，必须重载 snapshot。

### 4.5 Data DLC、Credential 与 Connection Profile

前端 Data Connector 通过 Credential Broker

项目管理页（ProjectOverview）的资源清单由 connector 的可选 `listResources` /
`removeResource` 钩子驱动（`sdk/frontend/index.d.ts`）：Core 只渲染框架与动作编排，
资源数据与移除语义归 DLC；宿主在 `extensionHost.tsx` 包装钩子并隔离错误。
模型列表页的动态模型获取走 `POST /api/v1/agent/llm/models`（引擎代理访问厂商
`/models`，凭据经租约机制，原始 Key 不回传渲染层）。 将秘密写入 OS vault，DLC state 只保存 opaque credential ref。`ConnectionProfile` 更新推进 `connection_generation`；其下多个 `DatabaseResource` 各自拥有 resource generation。普通网络连接、SSH/TLS 和 SQLite file-backed profile 由 Data DLC provider adapter 验证，Core 不保存镜像。

若资源清理失败，不能先删除旧 credential，否则仍在运行的旧连接无法被安全收尾。旧 profile 在 generation 更新后即使被并发请求持有，也不能创建新的可复用资源。

### 4.6 Data DLC Schema Catalog 与 Search

同步任务从权威数据库内省结构，在 `dbfox.data/state.sqlite3` 更新 table/column/relation/index 元数据并重建搜索文档。同步是 DatabaseResource-scoped；失败保留上一次完整 catalog，避免半同步结构成为 Agent Context。

Agent 通过 schema 工具按问题检索候选表，再按需 inspect；Context 只包含相关摘要和引用。

### 4.7 Data DLC SQL Safety、Execution 与 QueryRegistry

用户 SQL 和 Agent SQL 都必须进入统一安全链。策略根据 datasource read-only、环境和调用来源判定是否允许、需要 Approval 或拒绝。

执行前注册 execution ID，执行后无论成功失败都注销。取消路径：SQLite/DuckDB 调用 interrupt，PostgreSQL 调用 connection cancel，MySQL 使用独立连接 `KILL QUERY`。取消请求已发出不等于数据库立刻停止，所以最终结算仍检查 cancel/deadline。

### 4.8 Artifact Representation Gateway

成果信封通过 `GET /projects/{project_id}/artifacts/{artifact_id}` 按耐久 Project 归属恢复到现有投影，
支持不属于当前聊天的 Action Run 成果。实现为 `ArtifactRepository.get_for_project`、
`api/agent_results.py`、`conversationStore.loadArtifact` 与 `features/dock/dockViewContent.tsx`；
标签仍只保存身份。回归见 `test_conversations.py` 和 `artifactNavigation.test.ts`。

Artifact Representation API 接受 Artifact ID、Representation type 和通用 operation request，再把读取交给该
Artifact owner 在当前 Runtime snapshot 注册的 Provider。Data DLC 为 Result/Snapshot 提供
`dbfox.dataframe.v1`，负责验证来源资源、fingerprint/generation 和分页、排序、筛选、计数、导出参数；
Core 不理解 SQL、表结构或图表。

工件提供器可声明模型读取和通用文件交付。`artifact_read` 沿现有 Tool Runtime 读取已授权的不可变 JSON，
Dock 缺少专用视图时可按声明预览或下载。授权、用途与兼容规则见
[通用 Representation 合同](./artifact-representation-visualization.md#71-模型读取与文件交付)。

普通 Result 按来源 SQL 实时重执行并标记 `live_reexecution`；显式 Snapshot 返回
`durable_snapshot`。rows 只存在于 HTTP response 和当前组件状态。关闭工件、切换来源或发起新请求会
取消并释放旧页面。Visualization DLC 读取兼容 Representation，不依赖 Data DLC 私有服务，也不复制
Result rows 到 Conversation。

### 4.9 Session Core 与 Coordinator

Input admission 在单一短事务中创建 SessionInput、用户/助手 Message、Run 和初始 event，并用 idempotency key 防止重复接纳。Composer 的 typed Workbench Reference 与消息在同一 request 提交；Backend 从 `reference.authority` 派生 initial explicit authority、与 legacy durable intent 一次性 canonicalize 并冻结，Frontend 不双写 `requested_resources`。浏览或打开 Dock 不暗改 Conversation Intent。Coordinator 按 Session 竞争 lease，promote 一个输入并执行 Run。

同一 Session 未来 queue 输入不进入当前 Context；Session 间可以并行。lease 过期后旧 worker 的任何提交都会因 token 不匹配被拒绝。

等待审批或用户输入的 Session 不因排队输入自唤醒，由回答、取消、到期等明确转换恢复。`engine/agent/lease_heartbeat.py` 复用既有 owner/token 续租循环，供 Coordinator 和 `engine/dlc/action_runs.py` 的手工 ActionRun 使用；失租触发执行取消，正常完成与异常退出均收尾续租线程及执行器。

### 4.10 ReAct Harness

RunLoop 每轮：检查控制面 → 构建不可变 Turn → 流式调用模型 → 结算 Turn → 处理 tool calls → CompletionPolicy → 继续/修复/回答/部分回答/失败。模型等待受 Run deadline、per-Turn、request/connect、first-event 与 stream-idle 五层 watchdog 约束；SDK 尚未返回 stream 对象的等待同样可取消且有界。`waiting_model / streaming_answer / preparing_tool_call / executing_tool / waiting_approval / finalizing` 是 provider-neutral 耐久阶段投影。

Prompt 和 Context 在 Turn 创建时保存 hash；工具 schema 也物化并冻结。Core System Policy 保持 capability-neutral；DLC 的静态 `CapabilityGuidanceContribution` 只按当前 Project resource kind、实际 Tool 和相关 Artifact 激活，Core 合成为单一 system message 并持久化 guidance identity/hash。Project resource directory 在 Turn snapshot 中只保留 32 条摘要、kind counts 与 truncated 标记，完整目录通过只读分页 Tool 查询，不复制到 Input。模型 finish reason 不能直接决定 Run 完成，Runtime 必须检查工具结算、证据、Artifact、覆盖和预算。

### 4.11 Tool Runtime、Policy 与 Approval

Registry 以 `ToolKey(owner_id, local_name)` 注册工具定义、input/output schema、版本、capability、execution spec、状态消费和 Artifact spec。Turn 在 provider 边界确定性生成唯一 wire name 并物化为稳定快照；同 local name 的不同 DLC 不冲突。Platform built-in 显式保留原 wire name。

Resource kind 必须 namespaced；DLC provider/resolver 和 Tool 只能直接使用 `owner_id.*`。跨 capability 由 Agent 编排 Artifact/用户意图，不能把另一个 DLC 的私有 resolver 对象作为隐式 service locator。Installable in-process Tool 只接受 `network`/`filesystem_read`；`filesystem_write` 与 `subprocess` 必须使用现有 isolated worker，并由签名 manifest permission、Invocation Approval、frozen package digest、超时和进程树取消共同约束。该 worker 不构成不可信代码 OS sandbox。

Project discovery kind 只决定 Tool discoverability，不授予整个 Project。模型直接调用真实领域 Tool；Dispatcher 从 validated selector 或同一 Run Artifact 绑定精确 `(kind,id,version)`，写入 `agent_tool_invocations.resource_refs_json`，随后 Policy、Approval、resolver、retry 与 recovery 都只消费该 Invocation authority。已接纳 Input 不在 Run 中修改，也没有用户可见的 `select_project_resources` 控制步骤。

未知函数反馈仅列出本轮物化的有界准确名称，不创建别名或执行旁路；参数诊断只保留声明字段、有界索引和标准错误类型。详见[输入纠正与编辑合同](agent-tool-context-memory-contract.md#工具输入纠正与文件编辑agent-46)。

Policy 对规范化工具名和 canonical input 判定。Approval 与具体 Invocation/version/generation 绑定。ToolExecutor 执行 timeout、retry、concurrency、output bytes 和 cancel；未注册 isolated backend 的高权限 capability 会在注册阶段失败。

### 4.12 Artifact、Observation、Evidence 与 Memory

Transient Tool Result 可以在当前 ReAct step 内含有界 rows；它只在进程内 buffer 中短暂存在。Durable Observation 不含 rows，只保存摘要、Artifact IDs、计数、耗时、指纹和安全错误。

Session Memory 仅保存通用工作集、未解决问题、最近 Artifact/Evidence 引用和有界摘要。Catalog prior objects 不再作为 datasource-shaped Core Memory 投影；Data 上下文由当前 snapshot 中的 DLC context contributor 根据 frozen ResourceRef 按需提供。选中工件进入 Context 时只注入 reference metadata；模型若需具体值必须调用 owner tool。

### 4.13 Event Log、Snapshot 与 LiveStreamHub

领域变更与 committed event 在同一事务提交。Snapshot 从 canonical tables 现算，不从 event 重建全部业务状态。Event Log 保留最近窗口并有 replay floor；旧 cursor 收到 snapshot-required。

LiveStreamHub 承载 token、公开 summary 和工具进度。它是通知优化，不是 durable broker。SSE 顺序为先订阅 live，再 replay committed truth，从而缩小 replay/live 交界丢失窗口。

### 4.14 Security Audit 与 Diagnostics

SecurityAuditRecord 记录批准、拒绝、取消、导出和审计清理。details 递归脱敏并剔除结果负载。启动时执行 90 天/20,000 条保留策略；诊断包只带近 7 天/500 条。

诊断日志按 backend/frontend 分组并脱敏。清空日志与清空审计是不同操作；清空审计需要精确输入确认文字，并留下新的清理记录。

### 4.15 Backup、Restore 与 Runtime Reset

Backup 绑定 datasource generation、profile fingerprint、checksum 和来源库。Restore 先恢复到隔离目标并验证表，再以 generation compare-and-swap 切换 metadata；并发配置变化会导致冲突而非覆盖。

Runtime reset 只允许操作 private runtime root 内经过校验的路径，不接受任意用户路径进行递归清理。

## 5. 核心执行管线

### 5.1 应用启动管线

```mermaid
sequenceDiagram
    participant Launch as Dev Launcher
    participant Host as Electron Host
    participant Engine as FastAPI Sidecar
    participant Meta as Metadata DB
    participant Coord as SessionCoordinator
    participant UI as React Gate

    Launch->>Host: spawn + IPC instance ownership
    Host->>Host: requestSingleInstanceLock
    Host-->>Launch: primary
    Launch->>Launch: Vite createServer(strict 5173)
    Launch-->>Host: renderer-ready
    Host->>Engine: spawn with private runtime config
    Engine->>Meta: Alembic upgrade + SQLite pragmas
    Engine->>Engine: register built-in modules and verify optional extensions
    Engine->>Meta: prune security audit
    Engine->>Coord: start recovery coordinator
    UI->>Host: read startup state
    UI->>Engine: health with dynamic port/token
    Engine-->>UI: ready
```

启动持久化涵盖 migration、恢复扫描产生的状态变更和审计保留。装配根、Frozen Sidecar 构建和 Vite 共用内置模块清单。Vite 在构建时按每个模块的 manifest 生成延迟加载入口。Renderer 收到后端激活投影后注册对应视图。主进程和隔离 Worker 使用同一份内置源码摘要，工具与资源仍经过现有权限验证。旧安装登记与私有数据保留，内置能力由应用装配，退役模块退出运行时。初始化成功后才进入 ready，Coordinator 在 migration、模块装配和 audit prune 后启动。 [内置模块清单](../../engine/product_modules.json) · [发布与旧版升级合同](../quality/release-validation-matrix.md#sidecar-与-dlc-合同)

### 5.2 数据源保存与测试管线

```mermaid
flowchart LR
    FORM["Validated Form"] --> VAULT["Write secrets to OS Vault"]
    VAULT --> META["Commit metadata + generation"]
    META --> FENCE["Publish new profile / fence old"]
    FENCE --> TEST["Open bounded test connection"]
    TEST --> HEALTH["Persist sanitized health"]
```

保存成功与测试成功是两个状态，UI 不得同时显示“操作失败”和“连接成功”。更新失败要回滚 metadata 并处理新建 credential；资源切换失败不得删除仍可能被旧连接使用的 credential。

### 5.3 Schema 同步管线

触发：用户同步或 Agent schema refresh tool。输入：datasource ID/generation。输出：完整 catalog、search docs、同步状态。

顺序：获取 profile → 内省到临时结构 → 校验 generation → short transaction 替换 datasource-scoped catalog → rebuild search → 发布状态。网络失败、权限不足或 generation 变化都不得提交半成品。

### 5.4 Agent 输入到完成管线

```mermaid
sequenceDiagram
    participant UI
    participant API as Conversation API
    participant Session as SessionRepository
    participant Loop as RunLoop
    participant Model
    participant Tool as Tool Runtime
    participant Meta as SQLite

    UI->>API: content + mode + artifact IDs + idempotency key
    API->>Session: admit input atomically
    Session-->>UI: Session/Run IDs + cursor
    Loop->>Session: claim lease + promote
    Loop->>Meta: create immutable Turn/context/tool snapshot
    Loop->>Model: stream normalized turn
    Model-->>UI: live public deltas
    alt tool calls
        Loop->>Tool: policy/materialize/execute
        Tool->>Meta: settle invocation/observation/artifacts/events
        Loop->>Model: next Turn with transient result/reference context
    else answer candidate
        Loop->>Loop: completion and evidence review
        Loop->>Meta: answer/evidence/memory/terminal events atomically
    end
    Meta-->>UI: committed replay/snapshot
```

关键不变量：Turn 外不能改变已物化工具；结果行不进入持久 Context；terminal transaction 必须同时完成回答、证据、记忆和状态。

### 5.5 Approval 与 Question 恢复管线

Approval 由 Policy 产生，Question 只用于无法从数据库或工具解决的业务歧义。两者都是 canonical waiting entity。

批准时重新校验 approval status、Invocation、Run version、lease 和 datasource generation；通过后继续同一 Run。拒绝产生 rejected Observation，使 Agent 可以选择安全替代方案；若产品策略明确终止，才取消 Run。Question response 以 `respond` input 进入原 Session，不创建隐藏对话。

### 5.6 Streaming 与重连管线

```mermaid
flowchart LR
    SNAP["GET canonical snapshot"] --> SUB["Subscribe live"]
    SUB --> REPLAY["Replay events after cursor"]
    REPLAY --> MERGE["Reducer merge by ID/revision"]
    LIVE["Live notification"] --> MERGE
    MERGE --> GAP{"Gap / old cursor?"}
    GAP -->|"yes"| SNAP
    GAP -->|"no"| UI["Render"]
```

Heartbeat 只保持连接，不表示 Run 活跃。网络断开不取消 Run。重新连接不会重放 token 级 live 内容，而是用 committed Message 和 Activity 恢复产品状态。

### 5.7 Artifact Representation 读取管线

入口：`/artifacts/{artifactId}/representations` 发现能力，随后调用指定 Representation 的 `read` 或
`stream`。请求不包含 datasource ID、safeSql 或 rows。

Core 根据完整 Artifact type 和当前 Runtime snapshot 选择唯一 Provider，并限制 JSON/stream 响应预算。
Data Provider 验证 Artifact 关系、SQL 指纹和 generation，且只允许已知列、操作符与有界参数；响应明确
标记 original/read time、read ID、一致性和来源指纹。导出是安全审计动作。generation 变化返回安全的
stale 错误，不静默运行旧来源或回退到历史快照。

### 5.8 取消与进程恢复管线

取消命令先把 Run 置为 cancelling 并记录事件/审计，再通知 provider/tool/query；worker 在边界检查 cancel，最终提交 cancelled。迟到的模型或工具结果不能覆盖 cancelled。

进程重启后 Coordinator 获取新 lease，关闭残留 running Turn。对于未完成 Invocation：只读幂等工具可按原 ID 恢复；已知失败保持 failed；副作用未知进入 unknown，不自动重放。

### 5.9 Backup / Restore 管线

Backup：读取绑定 profile → 生成私有文件 → checksum → 持久化来源 generation/fingerprint。Restore：校验文件与来源 → 恢复到隔离数据库 → 验证结构 → compare generation → metadata cutover → fence旧连接。任一验证失败都不会替换当前 datasource。

### 5.10 诊断与审计清理管线

诊断加载汇总脱敏日志、运行环境和受限安全审计。复制诊断包只复制已脱敏 JSON。日志清理截断私有日志文件；审计清理需要用户精确确认，删除旧记录后立即写入 `security.audit.clear`。

## 6. 状态机摘要

### 6.1 Run

`created → queued → running → waiting_approval|waiting_input|cancelling|completed|failed → cancelled`

terminal state 不可逆；cancelled Run 不能完成。预算耗尽但存在可解释交付物时可以生成带限制说明的 partial answer，但当前 RunStatus 仍结算为 `completed`；partial 是回答语义，不是持久状态。

### 6.2 ToolInvocation

`requested → waiting_approval|authorized → running → succeeded|failed|rejected|unknown`

只有 succeeded 可以向当前 Turn 提供成功 Observation；unknown 必须显示不确定性并禁止自动重复副作用。

### 6.3 Plan Step

`pending → in_progress → completed|blocked|skipped`

一个 Plan 最多一个 in_progress；evidenceRequired step 完成必须引用 Artifact。

## 7. 一致性、幂等与并发规则

| 风险 | 机制 |
|---|---|
| 重复发送输入 | idempotency key + admission transaction |
| 两个 worker 执行同 Session | lease token + expiry + fencing |
| SQLite 丢失更新 | `BEGIN IMMEDIATE` + version/sequence checks |
| Provider 重复 tool call | stable Invocation ID + provider call/idempotency identity |
| Approval 后参数变化 | canonical input hash + invocation binding |
| SSE 重复/乱序 | cursor/live revision dedupe + gap reload |
| 数据源更新后旧连接复用 | connection generation + lifecycle fence |
| Result 历史与当前值混淆 | live_reexecution metadata + Evidence observedAt |
| 完成一半 | atomic terminal transaction |

## 8. 用户可观察性与内部诊断的区别

产品可观察性包括：正在分析的目标、动态计划、已检查的 Schema、正在执行的工具、等待批准、查询已完成、结果工件和证据链接。它要求稳定文案、状态和可点击来源。

内部诊断包括：异常栈、SQLAlchemy/driver 日志、provider request fingerprint、lease/version 冲突和性能日志。它只能进入脱敏诊断，不应直接渲染到 Activity Feed。

## 9. 验收清单

- 刷新页面可恢复 Message、Activity、Plan、Approval、Question、Artifact 和 Evidence。
- 断开 SSE 不影响 Run；重连无重复步骤或双回答。
- Artifact/Event/Observation/Memory 中搜索测试敏感单元格值为空。
- Result 只有打开工件后才返回 rows；关闭后前端释放。
- 数据源 generation 改变后 Result 明确拒绝旧来源。
- 高权限工具无 isolated backend 时注册失败。
- cancel 后迟到结果不能完成 Run。
- requiring-evidence Plan step 无 Artifact 时不能完成。
- 迁移单 head、前后端全量、类型、CSP、bundle、SBOM/license 和平台构建门禁有证据。

## 10. 条件扩展路线

- isolated worker hardening：若未来接纳不可信 DLC，必须另行实现 OS sandbox、network egress、CPU/memory quotas 与 secret isolation；当前 worker 只面向可信发布者包。
- Provider Route：在真实多模型需求出现时实现能力探测、路由原因、成本预算、fallback 条件和用户披露。
- Remote Web：独立设计服务端身份、tenant、queue、distributed lease、broker 和远程数据库连接。
- Eval depth：持续增加 injection、crash point、cancel latency、evidence coverage 和成本/质量基准。
