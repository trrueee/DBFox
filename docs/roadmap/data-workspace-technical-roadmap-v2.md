# DBFox 技术发展纲领与实现调研
> 文档类型：规划与技术调研（对话整理稿）
> 状态：草案
> 最后核验：2026-12-15
> 适用范围：原桌面基线 fd41823708e30f8cac7af8c46c451c9396469a86。新主干见 [V2 研发交接](../../v2/README.md)。
> 来源：项目负责人和 ChatGPT 关于内化、通用、专业、智能 UI、证据及飞书的讨论。
> 本文保留原回答 01–38 节及结论；聊天中的动态界面、图表和交互演示改为 Markdown、Mermaid 和可实现的交互说明，不是逐字聊天导出。建议能力不代表已实现。后续执行治理见 [AI 开发治理与需求追踪](ai-development-governance.md)。

## 01. 最终确定的发展方向

DBFox 转型为 **AI Data Workspace**：一个具备通用自主执行能力、专业数据处理能力、生成式交互界面和可信分析证据的智能数据工作空间。不再以全领域 Agent 扩展平台为目标，暂时不建设独立业务指标管理系统。

| 原则 | 当前阶段目标 |
|---|---|
| 内化 | 统一产品装配，消除不必要的 DLC 生命周期 |
| 通用 | 文件、代码、命令、工具、资源与工作面自由组合 |
| 专业 | 数据访问、分析计算、专业图表与数据交互 |
| 智能 | 生成式 UI、自由绘图、自适应回答与动态交互 |
| 可信 | SQL、Artifact、Evidence、资源引用与执行验证 |
| 协作 | 飞书、业务文档、企业任务与成果交付 |

现阶段专业性优先体现在数据工作的基础设施与交互体验，而不是提前固化行业知识。未来进入真实工作环境后，再决定是否建设结构化指标、语义层、治理、行业知识库和专门分析方法。遵循 YAGNI、渐进式设计、需求驱动。

## 02. 整体架构

```mermaid
flowchart TD
  A[DBFox AI Data Workspace] --> B[Conversation / Generative UI]
  A --> C[Workbench / Dock]
  B --> D[Response / Renderer / Reference / Action]
  C --> D
  D --> E[Agent Core]
  E --> F[Tool Runtime / Policy / Approval]
  E --> G[Session / RunLoop / Context / Event]
  E --> H[Artifact / Evidence]
  F --> I[Data / Workspace / Visualization / Execution / Documents / Feishu]
  I --> J[Resource / Tool / Representation / Adapter Contracts]
```

保留 Electron + React + FastAPI + SQLite、本地优先、模块化单体和现有 Agent Harness，不新增第二套执行引擎。逻辑架构不等于源码必须逐层调用。区分已有实现、建议实现、未来可选能力。

# 第一部分：内化与软件架构收敛

## 03. 内化不是取消模块化

现有代码：[product_modules.py](../../engine/product_modules.py)、[runtime_composition.py](../../engine/runtime_composition.py)、[extensionLoader.ts](../../desktop/src/features/dlc/extensionLoader.ts)。当前内置模块与历史 DLC 机制并存。

| 模块 | 最终处理 |
|---|---|
| Data、Workspace | 完整内化 |
| Visualization | 完整内化并增强表达能力 |
| Ecommerce | 舍弃独立模块，必要知识作为普通文档保留 |
| DLC Market、Installer | 删除 |
| 动态 DLC Loader | 静态模块装配 |
| DLC SDK | 提取必要内部合同，移除插件产品化部分 |
| Contribution Registry | 保留并简化 |
| Artifact / Evidence、Policy / Approval | 保留并增强 |
| Isolated Worker | 保留必要执行监督 |

采用 Composition Root + Modular Monolith + Adapter + Registry。建议职责结构：

```text
engine/
  agent/                  # Agent Harness
  tools/                  # Tool Runtime
  policy/                 # 权限与审批
  workspace/              # 文件资源
  local_execution/        # 本地执行
  data/                   # 数据访问与分析
  documents/              # 文档处理
  visualization/          # 可视化合同
  integrations/feishu/
  api/
  persistence/
  runtime_composition.py  # 唯一产品装配根
desktop/src/
  features/
    conversation/
    dock/
    workspace/
    data/
    execution/
    integrations/
  rendering/
    response/
    generative-ui/
    charts/
    documents/
    code/
    data-grid/
  components/
  stores/
  lib/api/
```

不机械搬迁目录，先明确职责、依赖方向与装配方式。Core 不依赖具体领域实现，模块通过统一合同提供能力，装配根建立依赖关系。Tool ID、Artifact Type、Resource ID、Representation ID 和 Alembic 迁移历史应保持稳定，避免破坏历史会话和成果。

# 第二部分：Generative UI 与智能回答

## 04. 生成式 UI 技术调研

| 技术 | 参考价值与决策 |
|---|---|
| [Google A2UI](https://github.com/a2ui-project/a2ui) | 声明式 Agent-to-UI，组件目录、数据绑定、用户操作、状态同步；重点验证集成 |
| [Vercel AI SDK](https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol) | 文本、工具结果、自定义数据的结构化消息片段及渐进渲染；参考而不替换 Python Harness |
| React | 保留现有可信组件渲染 |
| 受限 SVG | 支持自由绘图 |
| [Mermaid](https://mermaid.js.org/) | 可选标准流程、时序、ER 图引擎 |
| [Vega-Lite](https://vega.github.io/vega-lite/) | 保留专业统计图表主引擎 |
| [Vega](https://vega.github.io/vega/) | 高级自定义可视化 |
| 任意 JSX / JavaScript 执行 | 不作为默认方案 |

A2UI 的核心是 Agent 描述界面，而非直接执行模型生成的代码。先验证与现有 React、FastAPI、SSE、CSP 的兼容性，适配成本合理则采用协议，否则参考其思想构建轻量内部回答组件合同。不为新框架重写 DBFox。

## 05. 生成式 UI 的能力设计

同一条回答自然混排：

- 布局与信息表达：行列、网格、卡片、标题、说明、图标。例如两个并列卡片分别展示“数据来源：数据库、文件、API”和“分析能力：SQL、Python、统计”。
- 自由绘图与概念解释：模型组织 SVG 架构图、流程图、关系图、算法示意。示例：原始数据（散点）→ 数据处理（条目）→ 分析结果（柱状图）。
- 专业数据表达：指标卡、表格、统计图。如销售额 ¥84,000、环比 −16%，周一至周日趋势 10、10.2、9.8、10.4、9.5、9.1、8.4 万元（虚构演示数据）。

普通解释性 UI 不需要独立 Artifact，也不需要调用真实数据工具。

## 06. Rich Response 内容协议

当前：Markdown + Artifact Embed + Evidence Citation。

目标：

```text
Rich Response
  Markdown
  Layout
  Diagram
  Data Visualization
  Interactive Component
  Artifact Reference
  Evidence Reference
```

建议以 TypeScript 判别联合与 Pydantic Schema 定义合同。概念示例（非现有代码）：

```typescript
type ResponseBlock =
  | MarkdownBlock
  | ComponentBlock
  | DiagramBlock
  | ArtifactReferenceBlock;

interface ResponseDocument {
  schemaVersion: 1;
  blocks: ResponseBlock[];
}
```

```json
{
  "id": "block_01",
  "type": "component",
  "component": "grid",
  "props": {"columns": 2},
  "children": [
    {"type": "metric", "label": "销售额", "value": 84000, "unit": "CNY"},
    {"type": "metric", "label": "变化率", "value": -16, "unit": "%"}
  ]
}
```

上述为示意，具体递归组件 Schema 需要统一。模型生成内容和结构，React 使用可信真实组件渲染。

| 分类 | 第一版组件候选 |
|---|---|
| 布局 | Row、Column、Grid、Section |
| 内容 | Text、Heading、Markdown、Code |
| 视觉 | Icon、Badge、Divider、Progress |
| 数据 | Metric、Table、Chart |
| 图形 | SVG、Diagram |
| 交互 | Button、Select、Slider、Input |
| 引用 | Citation、ArtifactRef、ResourceRef |

不必一次支持全部组件；先保证稳定、可组合、可流式恢复。

## 07. 流式渲染机制

复用现有 SSE、Snapshot、RunItem，不引入第二套聊天传输。

```mermaid
flowchart TD
 A[Model Output] --> B[Incremental Parser]
 B --> C[Schema / Size / Reference / Security Validation]
 C --> D[Agent Event / SSE]
 D --> E[React Renderer]
```

文本可以逐 Token 展示，组件在达到可验证状态后渲染；块具有稳定 ID；单组件错误不导致整条回答失败；历史恢复基于持久化内容，不保存 DOM；最终提交继续通过 ResponseComposer 校验引用关系；普通解释性 UI 不创建独立 Artifact；不长期并行保存两份完整 Markdown 和 UI 回答。

# 第三部分：专业可视化系统

## 08. 保留 Vega，扩展交互能力

现有 [Visualization Backend](../../dlcs/dbfox.visualization/backend) 和 [Frontend](../../dlcs/dbfox.visualization/frontend/index.js) 已有 Vega-Lite、受限 Vega、visualization_create、DataFrame 数据绑定、Inline SVG、Workspace Canvas、Tooltip、PNG/SVG 导出、Selection 校验等基础。

保留并内化这些资产，增强数据点引用、图表配置编辑、选区与数据联动，后续实现多图联动。Vega-Lite 原生点选、区间选择、图例和坐标轴绑定；[Vega View API](https://vega.github.io/vega/docs/api/view/) 的 Signal 监听可连接图表交互与工作空间。不自研统计图表引擎。

## 09. SVG、Vega、生成式 UI 的职责区分

| 能力 | 主要用途 |
|---|---|
| SVG | 自由示意图、算法图、架构图 |
| Mermaid | 标准流程图、时序图、ER 图 |
| Vega-Lite | 常见统计图、趋势、散点、分布 |
| Vega | 高级组合图形、自定义可视化 |
| React UI Components | 布局、控件、卡片、状态 |
| Data Grid | 专业表格和结构化数据交互 |

仅当 Vega 确有不足才评估 ECharts、Plotly，不同时维护多个同类图表库。

## 10. 图表交互设计

演示场景：地区销售额（虚构，单位万元）华东 24、华南 15.6、华北 11.2、西南 7.8、东北 3.4。支持点击柱条多选地区、实时计算选区总额与占整体比例、重置、把选区发送给 Agent 继续分析。未选中地区时显示全量合计 62 万元。真实实现中选区引用应包含来源身份、版本与过滤条件，而非复制图形像素。

| Action | 行为 |
|---|---|
| Local Interaction | 本地排序、缩放、筛选 |
| Data Request | 后端重新读取、聚合、查询 |
| Reference | 将数据点、范围、维度引用到对话 |
| Agent Action | 请求进一步分析或修改成果 |

本地交互不必调用模型；需新数据时进入受控数据执行链；需解释时进入 Agent Run。禁止 UI 直接运行未经授权 SQL。

## 11. 图表的数据正确性

明确真实数据、用户数据、演示数据；全量聚合或有界采样；数据来源与查询时间；字段类型、单位、空值处理；筛选条件；数据是否变化。

当前 Visualization 有界数据页不能冒充全量统计。例如只读取前 500 行不能宣称全库统计。先由 SQL 或计算引擎完成全量聚合，再把适度结果交给图表。图表库负责表达，不是大规模计算引擎。

# 第四部分：Artifact、Evidence、SQL 与引用

## 12. 保留 Artifact 核心架构

| 模型 | 职责 |
|---|---|
| Message | 完整回答及内容结构 |
| UI Block | 回答内部视觉表达 |
| Resource | 真实文件、数据库、文档 |
| Artifact | SQL、数据集、图表、报告、执行成果 |
| Evidence | 支撑具体结论的已观察事实 |
| Representation | 资源与成果内容读取合同 |
| Surface | 对话与 Workspace 工作面 |

不意味着每个概念都必须有独立数据库表。

| 内容 | 是否独立 Artifact |
|---|---|
| 普通回答、概念示意图、演示指标卡、教学 SQL | 通常不需要 |
| 已验证业务 SQL、实际数据库查询结果 | 需要 |
| 可复用专业分析图表 | 需要 |
| 分析报告 | 建议需要 |
| 真实代码修改 | 需要相应变更记录 |
| 单纯打开已有文件 | 不需要 |
| 已执行脚本与重要结果 | 需要执行记录及必要成果 |

## 13. SQL 的展示与交互

三级展示：对话轻量 SQL 卡片（查询名、状态、数据源、耗时/行数等元数据）；展开 SQL（高亮、复制、引用、验证状态）；Workspace 完整 SQL 编辑器（验证、Explain、执行与取消、结果表、元数据、证据与导出）。

示例（未真实执行）：

```sql
SELECT region,
       SUM(paid_amount) AS sales
FROM orders
WHERE status = 'paid'
GROUP BY region
ORDER BY sales DESC;
```

保留 sql_validate → sql_execute_readonly 的不可绕过合同。编辑历史 SQL 应创建新草稿、验证与执行记录，不覆盖原历史 Artifact。

## 14. 统一引用体系

Resource Reference 指向可访问资源；Artifact Reference 指向某次成果；Evidence Reference 指向支撑结论的已观察事实。

```typescript
// 建议设计
type Locator =
  | { type: "file-lines"; start: number; end: number }
  | { type: "sheet-range"; sheet: string; range: string }
  | { type: "table-column"; column: string }
  | { type: "query-cell"; rowKey: string; column: string }
  | { type: "document-block"; blockId: string }
  | { type: "chart-selection"; selectionId: string };
```

复用 ResourceRef、WorkbenchReference、EvidenceLocator 合同，不新增多套互不兼容协议。引用悬浮展示摘要，点击打开相应 Workspace 来源。

## 15. Evidence 可信链路

```mermaid
flowchart TD
  A[结论: 销售额环比下降16%] --> B[Evidence: 本期84000 / 上期100000]
  B --> C[计算证据: SQL或Python]
  B --> D[业务口径: 文档]
  C --> E[Result Artifact / 原始观察]
  D --> F[飞书文档具体段落 / 版本]
```

普通业务文档就能表达排除退款订单等规则，不必先实现指标 DSL。分析结论同时引用业务口径和计算来源。引用存在不代表结论正确，仍需计算验证与支持关系检查。历史结果区分原始观察、快照和实时重查。

# 第五部分：统一 Data 模块

## 16. 数据源架构技术调研

现有 DataConnectionBoundary、Catalog、Workbook Service、SQL 安全链、Result Representation 应继续复用。

```mermaid
flowchart TD
 A[MySQL / PostgreSQL / SQLite] --> E[Data Source Adapter]
 B[DuckDB / ClickHouse] --> E
 C[CSV / Excel / Parquet / JSON] --> E
 D[飞书表格 / API] --> E
 E --> F[Catalog / Query / Dataset / Profile / Transform / Export]
```

| 技术 | 职责与决策 |
|---|---|
| SQLAlchemy | 连接、元数据反射，复用 |
| sqlglot | SQL 解析与方言，保留 |
| DuckDB | 本地文件分析和 OLAP，重点增强 |
| Apache Arrow | 列式数据交换，按需引入 |
| Parquet | 分析数据物化，推荐 |
| Pandas | 常用 Python 分析，支持 |
| Polars | 高性能本地分析，可选 |
| openpyxl | Excel 结构读写，按需复用 |
| Pydantic | 数据和工具合同，保留 |

DuckDB 原生读取 CSV、JSON、Parquet 等文件。Arrow 提供列式交换。无需第一阶段强制所有结果转换为 Arrow，也不自研 DataFrame 引擎。

## 17. 数据源统一的正确方式

统一身份、元数据、能力、权限、连接生命周期、结果合同，不强制所有数据源支持相同操作。

```python
# 概念性接口
class DataSourceAdapter(Protocol):
    def describe(self): ...
    def capabilities(self): ...
    def discover(self, request): ...
```

能力候选：SqlQueryable、SchemaDiscoverable、TabularReadable、RangeReadable、Materializable、Exportable、Writable。

PostgreSQL 原生 SQL，Excel 原始工作簿适合 Sheet/Cell Range；准备为分析数据集后再进行 SQL 计算。

## 18. 数据集物化

数据库查询、Excel/CSV、飞书数据 → Dataset Materialization → CSV / Parquet / Local DuckDB → SQL、Python、专业图表。

元数据建议：dataset_id、schema、source_reference、source_query_id、observed_at、content_hash、row_count、byte_size、storage_reference、retention_policy。

实际数据存于受控文件，不塞进 Agent SQLite 或 SSE。DuckDB 的文件、网络、扩展能力需额外限制，SQL 只读不代表只访问授权来源。结合 enable_external_access、允许路径、扩展控制和进程权限。记录来源、查询、时间、Hash、大小、保留期限。

# 第六部分：原子 Tool 体系

## 19. 借鉴 Coding Agent 的工具设计

Coding Agent 通过 Read / Write / Edit / Search / Shell / Test 自主组合。Data Agent 通过 Discover / Inspect / Query / Profile / Transform / Visualize 自主组合。不要为每个业务场景开发固定 analyze_* 工具。

## 20. 建议的 Tool 能力目录

| 类别 | 能力 |
|---|---|
| Resource | list、search、inspect |
| File | read、write、edit、move、grep |
| Workbook | inspect、prepare、range read |
| SQL | validate、execute readonly |
| Result | inspect、profile |
| Dataset | materialize、export |
| Execution | start、inspect、stdin、stop、result |
| Visualization | create、inspect、revise |
| Document | read、search、create、edit |
| Workbench | open、reference、focus |
| Feishu | search、read、update、send |

优先复用现有 sql_validate、sql_execute_readonly、workbook_inspect、workbook_prepare、result_inspect、result_profile、file_read、file_write、file_edit、file_search、command_start、command_inspect、command_stdin、command_stop、command_result、visualization_create。不要为命名整齐大规模重命名或增加重复包装。这是能力分类，不要求每个名字都成为独立 Tool。

## 21. 专业分析工具如何设计

| 需求 | 优先实现 |
|---|---|
| 普通聚合统计 | SQL |
| 数据清洗转换 | SQL / Python |
| 数据概况检查 | result_profile |
| 复杂统计分析 | Python |
| 图表表达 | Visualization |
| 高频且易出错的方法 | 确定性专业工具 |
| 行业业务规则 | 普通文档或项目知识 |
| 高频企业工作流 | 后续模板与自动化 |

例如实际使用发现漏斗分析反复出错，再沉淀专业 Tool。原子不是越细越好：以有意义操作、完整安全边界、可验证结果为单位。

# 第七部分：右侧 Workspace 与文件交互

## 22. 最终交互定位

右侧 Workspace 不是 DLC 展示面板或固定数据库后台，而是 Agent 与用户共同操作资源的通用工作面。

目标界面：左侧项目、任务、数据库、文件、飞书资源导航；中央 Agent 对话、执行状态、内联图表、结论与证据；右侧多标签 SQL、数据表、分析图表、脚本、文档与执行环境。用户可从对话中的结论打开对应 SQL、查看结果、选中数据继续分析。

## 23. 文件工作面的技术调研与选型

| 文件 | 推荐技术 | 第一阶段能力 |
|---|---|---|
| TXT / SQL / Python | CodeMirror 6 | 阅读、编辑、选区、Diff |
| Markdown | 现有 ReactMarkdown | 预览、源码、编辑 |
| CSV / JSON | DuckDB + Data Grid | 检视、筛选、查询 |
| Excel | Workbook Service / openpyxl | Sheet、Range、结构读取 |
| Parquet | DuckDB / PyArrow | Schema、预览、分析 |
| PDF | PDF.js | 页面预览、搜索、选区 |
| DOCX | python-docx 等候选 | 文本与表格提取 |
| 图片 | 浏览器原生图片组件 | 缩放、查看、引用 |
| HTML | 现有 HtmlPreview | 源码与隔离预览 |
| SQL Result | TanStack Table / Virtual | 分页、筛选、排序 |

CodeMirror 6 事务表达文档和选区变更；TanStack Table + Virtual 用于大表格；PDF.js 提供成熟阅读器基础。优先复用现有 CodeMirror、TanStack，不无故引入 Monaco。

## 24. 文件系统架构

Reader 负责 Agent 如何读取；Renderer 负责用户如何查看；Editor 负责如何安全修改。并非每种格式都需要编辑。

Excel 要区分工作簿、Sheet、单元格、公式、缓存值与格式；openpyxl 不负责重算公式，也不保证全部高级 Excel 特性无损往返。复杂文件优先另存新成果，保护原文件。

## 25. Workspace 统一打开合同

```typescript
// 建议设计，复用现有 WorkbenchReference / Dock Target
type WorkbenchTarget =
  | ResourceTarget
  | ArtifactTarget
  | ExecutionTarget
  | BrowserTarget;

interface Surface {
  id: string;
  target: WorkbenchTarget;
  rendererId: string;
  title: string;
  pinned: boolean;
  preview: boolean;
}
```

Agent 和用户通过同一导航能力打开资源，不为每种格式重做标签生命周期。

| 交互 | 要求 |
|---|---|
| 连续打开资源 | Preview 标签复用 |
| 固定标签 | 不抢占焦点 |
| 文件修改 | Hash / Version 冲突检查 |
| 编辑中切换 | 保留未提交草稿 |
| 选中代码 | 引用具体行 |
| 选中数据 | 引用范围、字段、行身份 |
| 图表选区 | 引用筛选条件 |
| 切换会话 | 恢复合法工作面 |
| 关闭工作面 | 不删除底层资源 |
| 大文件 | 分块、分页、按需读取 |

自由交互不等于无权限限制。

# 第八部分：飞书集成

## 26. 飞书 CLI 调研结果

[飞书官方开源 CLI（lark-cli）](https://github.com/larksuite/cli) 提供结构化命令输出，项目资料覆盖消息、云文档、多维表格、电子表格、云盘、任务、知识库及事件订阅等能力。[Extension](https://github.com/larksuite/cli/tree/main/extension) 是自研 Agent 集成、凭据管理、审计和能力裁剪的调研方向。实际接口、版本、授权范围必须通过原型验证。

## 27. 飞书的推荐接入方式

官方 CLI 用于常规文档、消息、表格、文件操作；官方 SDK / Event Consumer 用于实时任务和需要深度控制的集成。不重新封装数百个 API。

```mermaid
flowchart TD
 A[飞书开放平台] --> B[lark-cli / JSON]
 A --> C[Event / SDK / 长连接]
 B --> D[Feishu Adapter / Authorization / Audit]
 C --> D
 D --> E[Agent / Workspace / Data]
```

调研命令示例：`lark-cli event consume <EventKey>`，事件可通过 NDJSON 标准输出消费，具体语法与支持范围以实际安装版本验证。可尝试复用进程监督基础设施。长期监听不绑定某次 Agent Run，由独立集成服务监督。

## 28. 第一阶段飞书开发范围

P0：认证与状态、文档读取、知识搜索、消息与任务内容读取、电子表格/多维表格读取、创建报告文档、发送/回复消息。
P1：长连接事件订阅、自动任务接收、去重与恢复。
P2：定时业务分析。

最小闭环：读取飞书业务说明，结合本地数据库分析销售额，把结果写回飞书文档。无需先实现完整自动化任务平台。限制命令范围、验证输入输出、区分用户与应用身份、防止未经授权的数据外发。

# 第九部分：安全与工程质量

## 29. 防止生成式 UI 成为代码执行漏洞

| 风险 | 应对 |
|---|---|
| 模型生成任意 JS | 默认禁止直接执行 |
| SVG 恶意内容 | 元素和属性白名单 |
| HTML 注入 | Sanitize、隔离预览 |
| 图表外部数据加载 | Denied Loader、受控数据绑定 |
| 任意网络请求 | 默认禁止，按权限开放 |
| UI 直接调用数据库 | 后端 Action Gateway |
| UI 直接调用工具 | 重新进入 Policy / Approval |
| Electron 权限泄露 | Context Isolation、Sandbox、窄化 IPC、CSP |
| 超大组件树 | 数量、深度、体积限制 |
| 无限表达式 | 受限运算与资源预算 |

参见 [Electron 安全指南](https://www.electronjs.org/docs/latest/tutorial/security) 与 Vega 的 AST 表达式解释机制。保留现有 Vega 受限执行；不能把内化、只读 SQL、工作目录或进程监督误称为完整 OS 沙箱。

## 30. 状态所有权

| 状态 | 权威所有者 |
|---|---|
| Message / Run | 后端 SQLite |
| Artifact / Evidence | 后端持久化合同 |
| 数据库业务数据 | 真实数据源 |
| 文件内容 | 文件系统 |
| 飞书文档 | 飞书服务 |
| Dataset 快照 | 受控分析文件 |
| UI 组件定义 | 持久化回答文档 |
| 图表临时筛选 | 前端本地状态 |
| 用户未提交编辑 | 编辑器草稿 |
| 已提交修改 | 后端资源操作记录 |

坚持单一事实源，不复制相同业务数据到 Artifact、Message、SSE、Zustand、缓存并分别维护。

## 31. 测试与验收

保留 Python 类型检查、Alembic、Runtime 回归、Vitest、Electron、Sidecar 构建。

| 测试方向 | 验收内容 |
|---|---|
| 内化装配 | 无外部 DLC Bundle 也可运行 |
| Rich Response | 结构校验、流式展示、历史恢复 |
| Generative UI | 畸形输入、危险属性、渲染失败 |
| Visualization | 来源、全量与采样区分 |
| Data Source | 适配器权限和能力差异 |
| SQL | 验证链、只读、安全、取消 |
| Dataset | 完整性、Hash、来源、清理 |
| Workspace | 路径安全、冲突、标签恢复 |
| Evidence | 引用归属、历史一致性 |
| Feishu | 认证、权限、重复事件、发送失败 |

此前基线 fd418237 多项 CI 失败，优先恢复必要工程基线；不删除测试、不降低门禁或使用不合理 skip 证明完成。

# 第十部分：开发路线与优先级

## 32. 最终实施路线

| 阶段 | 工作内容 | 退出验收 |
|---|---|---|
| 0 工程基线 | 修复 CI、依赖审计、旧版本归档、迁移合同 | 保留功能通过必要门禁 |
| 1 内化收敛 | 移除 Ecommerce 与动态 DLC 产品形态，静态装配 | Data、Workspace、Visualization 随产品运行 |
| 2 统一数据与工具 | Adapter、结果合同、原子 Tool、Dataset | 数据库和结构化文件进入同一分析链 |
| 3 Rich Response | 生成式布局、自由绘图、SQL 卡片、专业图表、证据 | 自然混合文字、UI、可信成果 |
| 4 通用 Workspace | 资源打开、编辑、专业数据交互、图表联动 | Agent 与用户共同操作授权资源 |
| 5 飞书集成 | CLI、文档、消息、表格、交付 | 飞书知识和数据库分析闭环 |
| 6 实际业务驱动 | 真实工作、知识、评测与高价值专业能力 | 按实际问题决定指标/语义模块 |

非机械瀑布流程。每阶段用可实际使用的垂直任务验证，例如先跑通 Excel → SQL → 图表 → 证据 → Workspace。

## 33. 建议的研发资源分配

内化与工程质量 20%；Data 与原子工具 25%；Generative UI 与可视化 25%；Workspace 与文件交互 20%；飞书基础集成 10%。这是建议比例，不是工作量估算。生成式 UI 与 Data 工具同等重要，分别决定如何表达与实际能做什么。

## 34. 毕业设计验收场景

读取飞书业务分析说明，结合数据库与用户上传 Excel，分析销售变化，生成专业图表及交互报告并提供 SQL 与来源证据。

1. 读取飞书业务文档。
2. 发现数据库和 Excel 数据。
3. 检视数据结构与业务范围。
4. 自主生成、验证、执行 SQL。
5. 必要时编写 Python 分析代码。
6. 验证计算与数据质量。
7. 生成专业交互图表。
8. 用 Generative UI 表达结论。
9. 提供 SQL、文件、文档和 Evidence 引用。
10. 在 Workspace 查看并继续分析。
11. 通过授权交付最终报告至飞书。

无需先建设完整指标平台。

# 第十一部分：最终技术选型汇总

## 35. 技术决策表

| 领域 | 推荐 | 决策 |
|---|---|---|
| 桌面 | Electron | 保留 |
| 前端 | React + TypeScript | 保留 |
| 后端 | FastAPI + Python | 保留 |
| 元数据 | SQLite + SQLAlchemy | 保留 |
| Agent | 当前显式 ReAct Harness | 保留 |
| Tool | 当前 Tool Runtime + Pydantic | 保留 |
| 流式协议 | SSE / RunItem | 演进 |
| 富回答 | Response Blocks | 新增 |
| Generative UI | A2UI 思想与适配 | 调研 |
| UI 消息流 | Vercel AI SDK 思想 | 参考 |
| 自由绘图 | 受限 SVG | 建设 |
| 标准图 | Mermaid | 可选 |
| 专业图表 | Vega-Lite / Vega | 内化 |
| 表格 | TanStack Table / Virtual | 复用 |
| 文件编辑 | CodeMirror 6 | 增强 |
| PDF | PDF.js | 推荐 |
| Excel | Workbook Service | 增强 |
| SQL 解析 | sqlglot | 保留 |
| 本地计算 | DuckDB | 增强 |
| 数据交换 | Arrow / Parquet | 按需 |
| Python 分析 | Pandas / Polars | 支持 |
| 证据 | Artifact / Evidence | 增强 |
| 企业集成 | lark-cli / SDK | 新增 |
| 指标平台 | 暂不建设 | 延后 |
| DLC 市场与动态安装 | 移除 | 舍弃 |

## 36. 建议的技术调研资料

- [A2UI](https://a2ui.org/)：声明式 UI、组件目录与绑定。
- [Vercel AI SDK](https://ai-sdk.dev/docs/ai-sdk-ui/stream-protocol)：结构化消息和流。
- [Vega-Lite](https://vega.github.io/vega-lite/)：图表、参数、选区。
- [Vega View API](https://vega.github.io/vega/docs/api/view/)：Signal、事件、运行时。
- [DuckDB](https://duckdb.org/docs/stable/)：文件查询、分析、安全配置。
- [Apache Arrow](https://arrow.apache.org/docs/)：列式数据、IPC、Parquet。
- [CodeMirror](https://codemirror.net/docs/guide/)：事务、编辑器、状态。
- [TanStack Table](https://tanstack.com/table/latest/docs/overview)：专业表格。
- [PDF.js](https://mozilla.github.io/pdf.js/)：PDF 阅读。
- [Electron Security](https://www.electronjs.org/docs/latest/tutorial/security)：安全边界。
- [飞书 CLI](https://github.com/larksuite/cli)：企业文档、消息、表格、任务。
- [飞书 CLI Extension](https://github.com/larksuite/cli/tree/main/extension)：自研 Agent 集成、凭据与能力裁剪。

# 第十二部分：最终设计纲领

## 37. DBFox Architecture Constitution

| 原则 | 定义 |
|---|---|
| 产品垂直 | 专注数据工作 |
| 能力通用 | 自由组合基础工具 |
| 模块内化 | 统一装配，去除无必要插件生命周期 |
| 原子操作 | 真实、可组合、有意义 |
| 智能表达 | 自由组织回答、可视化界面 |
| 专业表达 | 数据、SQL、表格、图表具有专业语义 |
| 可信分析 | 重要结论具备真实证据 |
| 自由工作面 | Agent 与用户操作授权资源 |
| 单一事实源 | 不重复维护数据和执行状态 |
| 权限优先 | UI、代码、CLI 不得绕过安全合同 |
| 渐进演进 | 不提前建设未经验证的复杂系统 |
| 业务驱动 | 实际经验沉淀专业能力 |

## 38. 现阶段明确不做的事情

独立指标管理平台、完整语义层、行业专用 DLC、自研数仓、自研 BI、万能低代码、完整 IDE、多 Agent 平台、通用插件市场。不是否定价值，而是延后至需求真实成立。

## 最终总结

DBFox = Generative UI（智能表达） + Agent Tools（自由执行） + Data Engine（专业数据访问） + Visualization（交互图表） + Workspace（资源操作） + Evidence（可信依据） + Documents（文件文档理解） + Feishu（真实企业协作）。

先建设优秀的数据 Agent 工作环境，再通过真实数据分析工作培养业务专业性。

内化解决复杂度，通用保证能力上限，专业创造实际价值，智能 UI 改善表达与交互，Evidence 保障可追溯性，飞书连接企业工作环境。

### 依据与限制

原回答基于此前核查的 fd418237 源码及上述公开技术资料；本次保存不是新一轮源码或技术版本验证。Runtime、SQL 工件、Evidence、Vega、Workbook、文件预览和 Workbench 是已有资产；Rich Response、Dataset、增强 UI、完整文件编辑、飞书集成是目标设计。未运行集成原型，不代表已经实现。应通过治理基线、技术调研、实现和验收逐项验证。
