# Agent Dock 前后端架构与交互设计

> 文档类型：架构与交互设计规范（Architecture & Interaction Design）
>
> 状态：草案
>
> 最后核验：2026-11-26
>
> 适用范围：DBFox Core Agent 运行时（`engine/`）与桌面工作区（`desktop/src/`）的右侧 Dock 模块、左侧导航边界、以及 DLC 内容渲染接入契约。

---

## 一、 核心定位与三栏边界

DBFox 的三栏空间模型收口为严格单一的职责划分：

| 区域 | 核心职责 | 允许内容 | 明确移出 |
| --- | --- | --- | --- |
| **左侧 Sidebar** | **纯项目与对话导航** | 项目分组、`新任务`、项目下属对话列表（含线程状态信标） | DLC 连接器入口、资源目录树、数据源管理面板 |
| **中央 Workspace** | **人机对话与决策流** | 消息流、Plan、Tool 调用折叠组、Approval / Question、Composer | 重型静态管理表格 |
| **右侧 Dock** | **Agent 基础交互工作面（Core-owned）** | AI 自由调度与人机共同交互的 Canvas / Live Environment | DLC 私有管理后台（如 `core.project-workbench`） |

> **关键设计原则**：
> 1. **右侧 Dock 属于 Agent 基础内核**，而非各 DLC 的插件拼盘。AI 应用可以自由打开、更新、聚焦右侧工作面；用户也可以在右侧直接操作、编辑、圈选并把上下文回流给 Agent。
> 2. **耐久事实源在后端**（遵循项目核心不变量）：右侧 Dock 的打开状态、激活标签、Pin 状态与交互载荷以 SQLite 为耐久事实源，通过事件持久化 + SSE 增量同步到前端；Zustand 仅作内存投影，刷新或断线重连后完整恢复。

---

## 二、 现状问题诊断

基于当前源码核查，现有 Dock 设计存在以下结构性短板：

1. **后端状态易失（无持久化、无重连恢复）**
   - 现行 `engine/workbench_presentations.py` 中的 `WorkbenchPresentationBroker` 是一个**纯内存、4 秒超时阻塞、单次投递且无重连回放（no reconnect replay）**的临时代理。
   - 当 Agent 调用 `workbench_open_artifact` 或 `workbench_open_url` 时，若前端尚未就绪或用户处于其他会话，状态直接丢失；刷新页面或切换会话后，AI 曾经打开的工作面无法从后端恢复。
2. **前后端状态割裂**
   - 前端 `workspaceStore` / `artifactDockStore` 仅在客户端本地维护 Tab 列表，由 `useProductDockBootstrap` 兜底打开 `core.artifacts`，无法表达“Agent 正在工作流中持续更新某个工作面”的真实状态。
3. **非 Agent 职责混入**
   - `core.project-workbench`（`desktop/src/features/dock/coreDockViews.tsx`）把左侧资源/连接器的管理后台挂载到了右侧 Dock；同时 `dockViewComposition.ts` 保留了 DLC 注册顶级 `dockViews` 的入口，容易导致 Tab 膨胀与体验割裂。

---

## 三、 Agent ↔ Dock 交互设计

### 3.1 两类内核工作面（Surface Kinds）

右侧 Dock 统一收敛为两大类由 Core 托管的工作面：

1. **Canvas / Artifact（成果与协作画布）**
   - `core.artifacts`：当前会话的成果索引总览。
   - `core.artifact`：统一的内容渲染与交互宿主。**所有 DLC（SQL 结果表、可视化图表、代码/文件预览、3D/Shader/Story/Music 等）不再注册顶级 Dock 页面**，而是统一注册 `ArtifactView` 渲染器，由 `core.artifact` 托管。
2. **Live Environment（Agent 实时工具面）**
   - `core.browser`：Agent 驱动的内置浏览器视图。
   - `core.computer`：Agent 桌面操控（Computer Use）实时观察与接管视图。
   - `core.local-execution`：本地命令与长任务终端输出视图。

### 3.2 AI 主动调度与用户控制权仲裁

AI 自由使用右侧 Dock 时，必须避免“AI 频繁抢焦点打断用户阅读”：

| 场景 | 行为规则 |
| --- | --- |
| **首次呈递（用户未打开 Dock）** | Agent 产出关键 Artifact 或启动 Live Tool 时，自动展开 Dock 并聚焦该 Surface。 |
| **连续探索（Preview 槽位复用）** | Agent 连续查看多个中间文件或网页时，默认复用 `preview` 槽位（斜体标签），不无限新增 Tab；用户一旦编辑、Pin 或引用该内容，即固化为常驻 Tab。 |
| **用户已 Pin 某标签** | 若当前激活标签被用户 `Pin`，Agent 新建/更新其他 Surface 时**仅在后台更新并在标签上显示轻量状态微光**，不抢走当前焦点。 |
| **用户主动接管** | 对于 `browser` / `computer` / 可编辑 Artifact，用户点击接管或编辑后，锁定当前交互焦点直到用户释放或显式提交。 |

### 3.3 双向上下文闭环（Dock → Agent）

右侧 Dock 不是只读展示屏，而是输入上下文的另一半：

1. **轻量引用（Selection → Composer Reference）**：用户在右侧表格选中行、代码选中片段、或网页/图像圈选区域后，一键附加为 Composer 的 `ReferenceCard`（`@` 引用），随下一次提问发给 Agent。
2. **结构化动作回流（Surface Action → Agent Run）**：当 AI 在右侧呈递待确认的 SQL 草稿、表单或配置预览时，区分「本地草稿态」与「提交给 Agent」；用户点击确认/应用后，通过后端接口持久化动作并触发或恢复 Agent Run。

---

## 四、 后端内核架构（`engine/`）

### 4.1 持久化数据模型（SQLite + Alembic）

在会话模型下新增耐久的 Dock 工作面状态表（例如 `session_dock_surfaces` 与会话级 `active_surface_id`）：

- `id` (PK) / `session_id` (FK → `agent_sessions.id`, indexed)
- `surface_key`（会话内唯一业务键，如 `artifact:<id>`、`browser:main`、`execution:<job_id>`）
- `kind`（`artifacts` | `artifact` | `browser` | `computer` | `execution`）
- `title`、`target_id` / `target_url`、`state_json`（视图内部可恢复状态，如滚动位置/筛选条件/草稿）
- `is_pinned` (bool)、`is_preview` (bool)、`order_index` (int)、`version` (int)
- `created_at`、`updated_at`、`closed_at`

### 4.2 Core Builtin Tool 契约

升级/替换 `engine/tools/builtin/workbench.py` 中的 `workbench_open_artifact` / `workbench_open_url`，在 `engine/tools/builtin/registry.py` 注册为标准 Core 工具：

- **`dock_present`**：请求在当前会话 Dock 中打开或更新一个授权的 Surface（Artifact / URL / Execution / Computer）。**不再阻塞等待 4 秒前端回执**，而是直接校验权限、写入 SQLite 并发布持久化事件，立即返回确定性结果（`presented` / `updated` / `background_updated`）。
- **`dock_focus`** / **`dock_close`**：按 `surface_key` 显式切换或关闭非 Pin 的预览工作面，供多步骤 Agent 编排自身舞台。

### 4.3 事件先持久化再发布（SSE + Snapshot）

1. **权威事件**（写入 `engine/agent/events.py` 事件流后再广播）：
   - `dock.surface_presented`
   - `dock.surface_updated`
   - `dock.surface_focused`
   - `dock.surface_closed`
2. **Snapshot 恢复**：前端打开或切回任意会话时，Conversation Detail Snapshot 直接携带当前会话的 `dock_surfaces` 与 `active_surface_id`；随后通过 SSE `cursor` 增量追平，确保离线重连、多端/重启恢复零丢失。
3. **用户操作写回 API**：前端用户点击关闭 Tab、Pin/Unpin、拖拽排序或切换激活 Tab 时，调用窄化的 `PATCH /sessions/{id}/dock` 接口更新 SQLite，保证用户意志同样持久化。

---

## 五、 前端投影架构（`desktop/src/`）

1. **`WorkspaceDock` 与 Store 纯投影化**
   - `artifactDockStore` 与 `workspaceStore` 中的 Dock 状态改为**后端 Snapshot + SSE 事件驱动的只读投影 + 乐观 UI 操作写回**。
   - 保留 `WorkspaceDock.tsx` 现有的 Apple 风格铬层、`planDockTabWindow` 宽度自适应溢出菜单、以及紧凑模式返回对话区按钮。
2. **移除非 Agent 视图与收窄 DLC 注册面**
   - 从 `coreDockViews.tsx` 中移除 `core.project-workbench`。
   - 废弃 `dockViewComposition.ts` 中 DLC 直接注册顶级 `dockViews` 的能力；DLC 仅通过前端 SDK 注册 `ArtifactViewContribution`（渲染组件 + 选区上下文提取器），由 `core.artifact` 统一调度。
3. **左侧 Sidebar 保持极简**
   - `ProjectResourceSidebar.tsx` 保持「项目 → 对话」两级结构；项目配置、数据源连接管理等重型入口收口至项目管理入口（`ProjectOverview` / 独立设置弹层），不再占驻左右两栏。

---

## 六、 分阶段迁移路径

1. **Phase 1 — 后端持久化与事件化**：新增 Alembic 迁移（`session_dock_surfaces`）、实现 `DockSurfaceRepository` 与会话级 `PATCH /sessions/{id}/dock` API，将 `dock.*` 事件接入持久化事件流与 Snapshot。
2. **Phase 2 — Core Builtin Tool 升级**：以无阻塞持久化的 `dock_present` / `dock_focus` / `dock_close` 替代易失的 `WorkbenchPresentationBroker`（保留兼容期后下线旧 broker）。
3. **Phase 3 — 前端投影切换**：改造 `useProductDockBootstrap` 与 `artifactDockStore` 消费后端 Snapshot + SSE，用户 Tab 操作写回后端 API。
4. **Phase 4 — 清理非 Agent 视图**：移除 `core.project-workbench` 与 DLC 顶级 `dockViews` 扩展口，将所有能力视图统一收口为 `core.artifact` 渲染器。
