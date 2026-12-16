# DBFox 成熟组件复用审计与治理决策

> 文档类型：治理审计与决策
>
> 状态：已接受
>
> 最后核验：2026-12-09
>
> 适用范围：当前需求追踪矩阵、任务实施合同与组件准入

本次逐条核对矩阵的 81 项需求及其归属的 36 个任务，检查现有实现、依赖清单、Core Kernel 宪章与候选项目的官方资料。项目负责人于 2026-12-09 确认采用复用准则和以下任务合同增量，并继续本地任务验收。候选评估属于文档审计，具体版本的漏洞审查、安装包复验及性能比较由相应采用任务取证。 [需求追踪矩阵](requirements.yaml) · [实施路线](roadmap.md) · [实现地图](../architecture/implementation-map.md)

## 矩阵中已具备的约束和缺口

| 已审阅任务 | 判断 |
| --- | --- |
| `GOV-01`–`GOV-03`、`QA-01`、`QA-02`、`INT-01`–`INT-03` | 当前流程已有状态、证据、范围批准、依赖锁定和 Core 解冻机制。通用组件的选型顺序、拟分发版本取证及替换收益尚缺统一写法。归档、迁移和发布门禁可以直接复用。 |
| `DATA-01`–`DATA-03`、`TOOL-01`–`TOOL-03` | 现有 Data、Workspace 和本机执行的复用路径清楚。需要明确 Arrow、Pandas、Polars、dbt 各自的采用条件和运行边界，避免把候选组件误读成必装依赖。 |
| `UI-01`–`UI-05`、`VIZ-01`–`VIZ-03` | 矩阵已把 A2UI 放进调研，也保留了当前 Vega 路径。`UI-01` 应优先实测官方 Renderer 的直接接入；选区、审批和成果引用由现有 DBFox 合同承接。 |
| `EVD-01`–`EVD-03`、`WS-01`–`WS-03`、`DOC-01`、`DOC-02` | 版本、定位、草稿和提交归属属于 DBFox 产品合同。表格优先沿用 TanStack，阅读器任务需指定成熟解析器的对照、格式保真度和隔离验证。 |
| `FS-01`–`FS-04`、`EVAL-01`、`EVAL-02` | 飞书已有官方工具优先和真实授权前置。系统验收可以用同一场景比较组件取舍，并沿用阶段与延期决策。 |

## 候选组件比较

### Agent Runtime

现有运行时已有单一 RunLoop、版本化授权、审批、取消、事件回放和 Artifact 生命周期。先复用其 Provider、Tool、Representation 与现有验证入口。候选组件只有在某个现有缺口能清楚描述并独立验证时才进入原型。整体替换需另立 ADR，并按现有 Core 解冻批准流程验证运行时合同。 [Core Kernel 宪章](../architecture/core-kernel-constitution.md) · [现有 RunLoop](../../verification/testkit/legacy_loop.py)

| 候选及来源 | 功能和契合度 | 许可、依赖与分发 | 性能、维护和迁移 |
| --- | --- | --- | --- |
| Pydantic AI | 类型化模型、工具和结构化输出。可先验证独立 Provider 或测试接缝，保留原生 Responses 调用、工具身份与审批主体。 [官方测试接缝](https://pydantic.dev/docs/ai/guides/testing/) | MIT。只评估所需 Provider 依赖及其间接依赖，在 Frozen 环境核对导入和离线分发。 [许可证](https://github.com/pydantic/pydantic-ai/blob/main/LICENSE) | 单接缝可对照流式解析开销及错误分类，退出成本低。整体 Agent API 接入会涉及消息、调用调度和持久状态迁移。 |
| Pydantic AI Harness | Pydantic AI 官方能力库。可单独考察一个有明确缺口的上下文或能力组件。完整 Coder、工作区与命令链同现有实现重叠。 [官方 Harness](https://pydantic.dev/docs/ai/harness/) | MIT，0.x 接口存在小版本变动。核对所选 extras、默认工具、文件权限及联网行为。 [版本说明](https://github.com/pydantic/pydantic-ai-harness) · [许可证](https://github.com/pydantic/pydantic-ai-harness/blob/main/LICENSE) | 比较上下文大小、整轮调用成本、打包大小与升级影响。单能力验证可撤销，整体采用会重复承载工作区、审批或持久状态。 |
| LangGraph | 图、检查点和中断适合明确存在状态分支的外部工作流。可作子任务隔离对照，DBFox 的 Run、审批与证据保留当前权威。 [检查点与持久化](https://docs.langchain.com/oss/python/langgraph/persistence) | 核心 MIT。单独核查 checkpointer、存储和部署依赖。需要验证中断恢复和重试时的副作用。 [许可证](https://github.com/langchain-ai/langgraph/blob/main/LICENSE) | 对照 SQLite 写入、恢复耗时和重复调用。替换现有 RunLoop 意味着历史状态、游标、工具语义及恢复迁移，成本高。 |
| OpenCode | 编码 Agent、CLI 和客户端/服务端 SDK。优先作为独立评测对照，只有明确的编码集成缺口才评估进程边界上的适配。 [官方 SDK](https://opencode.ai/docs/build/sdk/) | MIT。固定 CLI 或服务端版本，核查可执行文件分发、更新和配置文件。单独验证 DBFox 授权与 OpenCode 自身权限的交集。 [权限](https://opencode.ai/docs/permissions/) · [许可证](https://github.com/anomalyco/opencode/blob/dev/LICENSE) | 需要测冷启动、进程常驻、日志和取消清理。采用其整套会话机制会引入第二份运行与凭据状态，迁移成本高。 |

Agent 原型在同一个现有回归场景对照调用顺序、审批后恢复、取消、进程重启、重复投递与证据关联。收益按调用适配量、p95 延迟、包大小及维护面记录。任何 Runtime 整体替换需单独证明历史会话、冻结 Run、事件游标、未结算调用与旧 Artifact 的升级及回滚。 [现有验证目录](../../verification/bench/core/) · [解冻规则](../architecture/core-kernel-constitution.md#6-解冻规则)

### Generative UI 和数据网格

| 候选及来源 | 功能和契合度 | 许可、依赖与分发 | 性能、维护和迁移 |
| --- | --- | --- | --- |
| A2UI 官方协议、SDK 与 `@a2ui/react` | `UI-01` 优先直接验证官方 Core/React Renderer，服务端 SDK 按实际需要选用。优先复用其组件目录、数据绑定和增量更新。把同一版 A2UI 消息作为 Rich Response 的一种受限负载，Pydantic 与 TS 对照同一协议和组件目录。DBFox 负责消息事件、授权动作、Artifact 引用和恢复。Vercel 的结构化流用于传输对照。 [官方 SDK 与 Renderer](https://a2ui.org/concepts/sdks/) · [组件目录](https://a2ui.org/concepts/components/) | Apache-2.0。对照正式发布包的协议版本、React/Vite 兼容、供应链与本地打包。仅注册已批准目录和动作，验证未知类型、图环、超限及网络请求。 [许可证](https://github.com/a2ui-project/a2ui/blob/main/LICENSE) | 测首屏渲染、增量更新、断流重放、包体增量和卸载后内存。只有官方路线无法满足合同才考虑局部适配。历史回答按保存的协议版本恢复。 |
| TanStack Table / Virtual | 当前已有表格、虚拟列表和 DataFrame 分页。继续以 DataFrame Provider 负责排序、筛选、计数和授权，TanStack 负责显示与局部交互。 [当前表格](../../desktop/src/features/workspace/artifacts/table/ArtifactTableGrid.tsx) · [官方服务端处理指南](https://tanstack.com/table/latest/docs/guide/client-side-vs-server-side) | MIT。沿用现有前端依赖和锁文件，真实工作面继续使用版本化数据接口。 [Table 许可证](https://github.com/TanStack/table/blob/main/LICENSE) | 基线迁移成本最低。先测滚动、列选区和远端窗口，分别统计渲染与数据请求耗时。 |
| AG Grid Community | 若现有方案出现可测量的列、编辑或交互缺口，使用同一 DataFrame 合同试验 Community 的 Infinite Row Model。服务端分组聚合等 Enterprise 能力不计入 Community 覆盖。 [行模型](https://www.ag-grid.com/react-data-grid/row-models/) | Community 为 MIT，Enterprise 受商业 EULA 约束。核对实际导入模块、样式、打包与安全更新。 [版本比较](https://www.ag-grid.com/react-data-grid/community-vs-enterprise/) | 对照首屏、滚动 p95、内存、包体积及选区回传。替换现有表格还需迁移列状态、请求语义和测试，稳定模块以实测收益为前置。 |

### 数据工程

| 组件及来源 | 功能、分发与采用条件 |
| --- | --- |
| DuckDB、SQLAlchemy、sqlglot | 继续复用已锁定的 DuckDB 1.5.6、SQLAlchemy 2.0.51、sqlglot 30.25.0。DuckDB 负责本地表格处理、物化和 Parquet，SQLAlchemy 负责已接入的连接与反射，sqlglot 继续服务 SQL 校验。三个项目的主仓采用 MIT。验证锁定版本的扩展加载、外部访问、只读连接和已校验 SQL 边界；比较查询延迟、读取批次、取消释放和 Windows 二进制分发。 [仓库依赖锁](../../requirements.lock) · [DuckDB 许可证](https://github.com/duckdb/duckdb/blob/main/LICENSE) · [DuckDB 安全](https://duckdb.org/docs/stable/operations_manual/securing_duckdb/overview) · [SQLAlchemy](https://www.sqlalchemy.org/) · [sqlglot 许可证](https://github.com/tobymao/sqlglot/blob/main/LICENSE) |
| Arrow | Apache-2.0。`DATA-007` 保持按需。同进程验证 C 数据接口，跨进程验证 IPC。用代表样本核对列式交换、拷贝次数、Decimal/NULL 保真与内存释放，并评估 PyArrow 原生包体和分发。采用点限定在通过验证的交换边界。 [Arrow C 数据接口](https://arrow.apache.org/docs/format/CDataInterface.html) · [Arrow IPC](https://arrow.apache.org/docs/format/Columnar.html#serialization-and-interprocess-communication-ipc) |
| Pandas、Polars | Pandas 为 BSD 三条款，适用于在授权工作目录复算统计；优先在可重建的项目环境固定 Pandas 与 NumPy 等传递依赖，由现有 Broker 审批和监督。Polars 为 MIT，惰性查询可用于有实际证据的内存或吞吐缺口。按同一 CSV/Parquet 样本比较结果、峰值内存、时延与 Windows wheel 成本。`TOOL-010` 保留按需状态。 [Pandas](https://pandas.pydata.org/about/) · [Polars 惰性 API](https://docs.pola.rs/user-guide/concepts/lazy-api/) · [Polars 许可证](https://github.com/pola-rs/polars/blob/main/LICENSE) |
| dbt OSS | 当存在重复的模型变换、测试和血缘需求时，作为授权项目中的外部工具评估，优先验证官方 DuckDB 适配。dbt OSS 源码及 OSS 构建使用 Apache-2.0；完整产品二进制另有条款，必须分别核对。原型使用隔离测试数据，比较安装、冷启动、连接权限、写入审批、产物映射和升级成本。涉及交互 SQL 时继续使用现有校验与执行链。 [DuckDB 适配](https://docs.getdbt.com/docs/local/connect-data-platform/duckdb-setup) · [dbt 许可证区分](https://www.getdbt.com/licenses-faq) |

### 文档与专业可视化

| 组件及来源 | 功能、分发与采用条件 |
| --- | --- |
| PDF.js、pypdf | PDF.js（Apache-2.0）优先验证分页预览、文字层和选段，Electron 内打包 worker 及静态资源。只有检索或离线抽取缺口时比较 pypdf（BSD 三条款）。对照页码与选择定位保真、首屏、内存和 worker 回收，测试损坏、加密及过大文档。选择已修复版本，验证 viewer 隔离、权限和 CSP。 [PDF.js](https://github.com/mozilla/pdf.js) · [PDF.js 安全公告](https://github.com/mozilla/pdf.js/security/advisories/GHSA-wgrm-67xf-hhpq) · [pypdf 许可证](https://github.com/py-pdf/pypdf/blob/main/LICENSE) |
| Mammoth / python-docx、既有 CodeMirror 与 Markdown | Mammoth（BSD 两条款）验证 DOCX 基础语义预览，转换结果沿用独立净化和隔离；python-docx（MIT）按明确的段落、表格或编辑能力评估。文本、SQL、Markdown 继续复用 CodeMirror、React Markdown 和 `rehype-sanitize`，XLSX 沿用 openpyxl。测表格/图片保真和引用定位，限制压缩、嵌入资源和解析预算。编辑先经 owner 检查原件哈希及版本，验证变换后数据和失败恢复。 [Mammoth 安全说明](https://github.com/mwilliamson/mammoth.js#security) · [python-docx](https://github.com/python-openxml/python-docx) · [现有附件契约](../architecture/conversation-attachments.md) |
| Vega-Lite、Vega、Mermaid | 保留现有 Vega-Lite/Vega（BSD 三条款）、解释器与封闭 loader。图表继续复用 DataFrame、Evidence 与现有控件。Mermaid（MIT）只在有实际需求的流程图或结构图中验证，输出仍走同一 SVG 净化/CSP 约束，禁用外部请求与未批准交互。对照图表首帧、信号延迟、内存、包体与回收，涵盖大图、错误规格和历史重读。 [Vega 许可证](https://github.com/vega/vega/blob/main/LICENSE) · [Vega-Lite 许可证](https://github.com/vega/vega-lite/blob/main/LICENSE) · [Vega CSP 解释器](https://vega.github.io/vega/usage/interpreter/) · [Mermaid 许可证](https://github.com/mermaid-js/mermaid/blob/develop/LICENSE) · [Mermaid 安全级别](https://mermaid.js.org/config/schema-docs/config-properties-securitylevel.html) |

## 最小增量修订

### 1. 在现有工程入口补统一选型规则

实施路线和 `CONTRIBUTING.md` 共用现有质量准则作为入口，任务合同按以下规则验证。 [技术调研与复用准则](../quality/technical-investigation-and-reuse.md)

> 涉及通用技术、新子系统或复杂基础设施的任务按顺序检查四条路径：复用 DBFox 已有实现、直接使用成熟开源组件、进行最小适配、缺少合适方案时自行实现。首次实施前在该任务的证据文档记录所选路径和排除理由。候选进入依赖或产品分发前，比对覆盖、架构兼容性、确切制品的许可证及间接依赖、漏洞记录、安装打包、性能、维护和迁移回滚成本。基线和候选使用同一代表样本。涉及 Core 冻结语义、既有稳定模块迁移或新增系统权限时，依现有流程另行批准。

替换稳定模块须证明实际收益，并给出可回滚的迁移方案。架构形式、自研比例和代码所有权不能单独成为重复实现的依据。确需阶段性并行时，先记录唯一权威、兼容期限、负责人、观测和退出条件，最终收敛至同一生产链。Resource、Artifact、Evidence、Policy、Workbench 及授权的数据分析与成果交付语义作为候选评估的共同前置。

单份选型证据可沿用现有任务文档，建议记录需求 ID、现有入口、可复用候选和版本、所选路径、风险、可重跑命令、结果、负责人及复评/退出条件。许可和安全结论针对实际发布制品、锁文件和传递依赖。性能与分发结论引用相应产物或 CI。任务通过现有 `read`、`constraints`、`verification` 和 `evidence_refs` 承载这些记录。 [现有生命周期](roadmap.md#生命周期) · [工程门禁](../quality/engineering-gates.md)

### 2. 只对已有任务合同追加选型约束

| 任务 | 建议改动的位置和内容 |
| --- | --- |
| `GOV-03` | 在 `verification` 增加验证复用选型记录是否完整。Runtime 整体替换只进入单独 ADR 与解冻审查，矩阵继续保留现状。 |
| `UI-01` | 在 `constraints` 追加优先验证直接采用官方 A2UI 协议、SDK 和 React Renderer；在 `verification` 增加版本、一致性、CSP、断线和动作权限的原型差异记录。`UI-02`–`UI-05` 消费该决策。 |
| `TOOL-03` | 在 `verification` 追加受控分析解释器、上游版本及依赖锁证据。`DATA-01`–`DATA-03` 继续采用现有技术；Arrow、Polars 保留已有可选条件，dbt 以真实重复变换作为评估信号。 |
| `WS-03` | 保留 TanStack 优先约束。在 `verification` 追加基于同一个 DataFrame 的差距证据，只有证据表明存在缺口才比较 AG Grid Community。 |
| `DOC-01`、`DOC-02` | 在 `constraints` 中明确成熟解析器/阅读器优先，并按 Reader、Renderer、Editor 各自的职责验证；`verification` 加入危险输入隔离、资源预算、定位保真和提交冲突。 |
| `VIZ-01`、`UI-04` | 在现有验证中明确 Vega 路径与 CSP 解释器继续复用；如果图示确有必要，限定 Mermaid 的原型范围和 SVG 净化测试。 |
| `QA-01` | 在 `verification` 引用已有锁文件、依赖审计、分发和许可证证据。新版本或新增制品用这套门禁复验。 |

正式采纳时按现有 `scope_approvals` 记录受影响的任务 ID 和决策链接。`scripts/check_roadmap.py --compare-ref` 已把任务合同变化纳入范围比较。初次落实使用现有 PR 审查和证据检查，后续只有出现可重复、可机器判定的遗漏才考虑新增校验。 [矩阵校验脚本](../../scripts/check_roadmap.py)
