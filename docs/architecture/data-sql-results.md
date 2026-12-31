# Data、SQL 与结果链

[Pi 与数据引擎互操作实测](../quality/pi-data-interop.md) 记录调用方式、计算位置及类型交换的选择。跨源绑定使用 `bounded-duckdb.v2`，由专用写连接只读挂载已核验的输入，拒绝残留 WAL，直接在 DuckDB 内合并。旧 v1 记录可读取，两版输出身份分离。模型 SQL 仍由独立的校验和只读执行链处理。

> 文档类型：架构说明
>
> 状态：当前
>
> 最后核验：2026-12-28
>
> 本次核验：项目知识与查询结构
>
> 代码边界：`dlcs/dbfox_data/`、`engine/representation.py`、`engine/api/agent_results.py`

[分析准备画布](analysis-flows.md)复用本链路，提供跨源流程、复合键探查、可编辑的差异查询与快照复用。

## 1. 所有权

Data 是随产品交付的内置模块。Core 拥有 Project identity、冻结的 `ResourceScopeRef`、工具与审批生命周期和 Artifact/View envelope。连接、数据库、Catalog、SQL、结果、备份与 Data Workbench 由 `dbfox.data` 拥有。

```text
Project
  └─ dbfox.data project binding
       └─ ConnectionProfile
            ├─ DatabaseResource
            └─ DatabaseResource
                 └─ schema/table/column objects
```

`ConnectionProfile` 表示如何到达服务器，`DatabaseResource` 才是 Agent authority。Schema、Table 和 Column 是 provider object，不扩张为 Project Resource。Data durable state 位于 DLC 自己的 `state.sqlite3`；Core 数据库不镜像连接、Catalog 或查询历史。

## 2. 资源授权

Data Connector 通过公开 resource provider 暴露 Project 内的数据库 identity。发送消息时，Conversation intent 与本条显式选择交给 Core admission；服务端发现 Project resources、校验 identity、附加 canonical version，并把冻结 refs 写入 `AgentSessionInput.resource_refs_json`。

Tool 只能从 `ExtensionToolRunContext` 读取已授权资源。多个数据库同时被授权时，Tool 必须接收明确的 `database_id`；不得读取左栏 focus、active datasource、Project membership 或任何 fallback。

Catalog 是可重建的派生缓存，必须绑定 connection/resource generation。反射提交在同一事务中核对来源版本；配置换源或恢复后使缓存失效，旧反射不能覆盖新来源。Data 私有 schema v5 仅清理无法证明来源的旧目录缓存，保留连接、资源、结果与备份。Workbench 目录请求和树状态也按来源版本隔离，同源刷新保留进行中的加载。

`catalog_overview` 和项目 Workbench 的 `catalog.overview` 同时返回资源代次及支持的操作。数据库与已准备的 DuckDB 数据集支持 SQL、Schema 检视、表格读取和结果导出。原始 Excel 通过 `workbook_inspect` 声明范围检视和准备数据集，以原附件 ID 和内容摘要识别。完成 `workbook_prepare` 才会获得可查询的 DuckDB 资源及独立代次。能力描述用于选择现有工具，具体操作仍按本次授权、来源版本和执行策略准入。产品分析路径只读，数据库连接配置中的读写标记不授予写入能力。 [数据源本地验证](../roadmap/evidence/data-01.md)

### Pi 如何探索陌生数据

需要交互式交付时，参见[对话和工作区中的交互文档](interactive-documents.md)。界面可以按页读取已引用的查询快照，也可以在用户操作后读取项目计算程序生成的 JSON 文件。

授权资源目录给出本轮允许访问的来源。先按目的区分已知线索和未知结构。已知术语可直接检索，未知结构可从概览、表清单或项目资料开始。不要为了探索而把全部结构、业务行和历史结果加入提示词。[Pi 扩展](https://docs.pi.dev/latest/extensions)将 Data 工具注册到同一会话。未直接声明的可用工具可用 tool_search 加载，或在 [Codemode](https://docs.pi.dev/latest/codemode) 中通过 searchTools 发现。Data 工具通过 structuredContent 交给脚本有界观察对象。直接检查 status 后处理 facts，无需再次解析 JSON。检索返回唯一直接路径的 sql_validate_input 时可在脚本内复核并原样传递。只向模型交回有用的差异、待证实的假设和引用。详见[原生工具加载与恢复](../quality/pi-harness.md)。

| 需要判断的问题 | 可组合操作 | 保留的限制 |
| --- | --- | --- |
| 数据在哪里 | catalog_overview 查覆盖，schema_list 分页，schema_search 一次对一至四个概念检索。schema_search 和 schema_discover 可用 distinct_tables 按查询保留每表最强命中，并提示可能的英文单复数变体 | 默认检索保留同表多列。修订号为零时先刷新数据库目录。按来源分别比较，分数只用于批内排序 |
| 对象如何关联 | 根据匹配列、主键和最多三跳的外键路径找桥表，用 schema_inspect 检查实时结构、入边、出边和已确认知识 | verified 表示目录声明。方向始终从引用表指向被引用表。同名同类型仅是线索。共享父表、平行角色及多条最短路径需要区分 |
| 一行代表什么 | sql_validate 的 profile.left 指定 table 和有序 columns。只给左侧可测复合键缺失、去重和重复。加 right 检查同一来源两侧的匹配行、未匹配行、连接行数和[双向键覆盖与放大](../quality/key-coverage.md) | 等值连接按列位置配对。含空值的元组计入未匹配行。many_to_many_keys 按左键统计。行覆盖率不证明业务含义。[历史键画像](../quality/query-context.md)只提示曾经检验的列组 |
| 值如何编码 | 单侧 profile 加 top_k 可取最常见的一至二十个联合取值。k0、k1 等对应输入列，freq 计组内行数，total_rows 和 total_groups 是截取前分母，含空值组 | 返回真实值，仅按任务需要调用。空表没有分组行。大表全量聚合可能昂贵，限定范围时改用带过滤条件的只读查询。已有结果可用 result_profile 看样本 |

profile 与 sql 二选一。键名必须精确解析到当前目录。复用已有 SQLGlot 标识符引用、TrustGate 和 EXPLAIN，后续 sql_execute_readonly 只接受不可变校验 Artifact。两个键分别聚合后计算连接基数，减少明细展开。跨库仍使用受控的数据集计算，Pi 中的候选比较无需把两库原始行交给模型。已准备文件的 main.data、来源列和显示名通过同一检索入口发现。

**上下文与失效。** 目录检索和实时检查携带来源、资源代次和目录修订。实时检查先核对完整结构和获准分享的知识，再按字节分配各目标的观察空间。section_counts 是各部分总数，next_cursor 只续读一个目标。再检查时对完整结构与来源计算指纹，变化则要求重读。分页仍需重新反射，不提供跨请求事务快照。额外说明超出预算时在 omitted_context 列出省略项。数据值、注释及附件内容均按不可信输入处理。

**选择与成本。** 旧系统中值得保留的边界包括连接授权、实时反射、人工确认和撤回、不可变查询及可重用结果。参考 [CHESS](https://arxiv.org/abs/2405.16755) 对检索与结构筛选的分工，采用元数据先召回、原文校验、局部关系扩展、按需测量。数据库目录复用 [SQLite FTS5](https://www.sqlite.org/fts5.html) 的倒排检索，对名称和注释构造一至三字符片段以支持短中文词和带分隔符的标识符。常见短词仍会命中很多对象。首次回填和刷新增加写入、空间及锁占用。已确认别名由原知识生命周期控制。当前证据不足以支持新增嵌入模型、外部检索服务、全库值索引或独立 Agent 循环。没有新增第三方依赖。

**升级。** Data 自有 state.sqlite3 从版本 6 升至 7，事务内重建外键表并保留旧列对。[SQLAlchemy Inspector](https://docs.sqlalchemy.org/en/20/core/reflection.html) 的外键序号仅在本次反射的引用表内有效。旧记录没有分组，检索提示刷新后恢复路径，不猜测组合。刷新会按原合同改变目录修订并使旧知识待复核。升级前应保留一致备份，旧版无法打开版本 7。回滚需恢复升级前的状态库。索引随目录替换而更新，不写源库。复验见[实际数据对照](../quality/data-discovery.md)和[升级与分页回归](../../verification/tests/system/test_catalog_navigation.py)。

### 从检索命中继续探索

沿用本地 FTS5 和原文复核。按表探索时拆分蛇形、驼峰和缩写标识符。命中页补充相关注释片段、字段类型、可空性、键成员和命中依据。`row_count_estimate` 是目录估计，`captured_rows` 是文件捕获行数。检索不会启动业务数据扫描。已有解释参与别名匹配，`confirmed_match` 只给出命中的术语、修订和别名。可把术语传给 `schema_inspect.knowledge_term`，按实时结构核对共享定义和适用范围。

单次检索按表达式保留连续的一页。`continuations` 中的 `query_index` 从零开始，取原表达式单独调用 `schema_search`，保持来源和 `distinct_tables` 相同。`repeat_in_schema_search` 列出摘要未展示完整的表达式，需单独从头查。游标绑定资源版本、目录修订、检索参数和知识变化，不能充当授权。深分页会重新计算更长的排名前缀，已知对象可直接检查。

宽表可用 `column_terms` 按列名、注释或类型任选匹配，空数组省略列明细并保留键与关系。`column_scope` 给出总列数、匹配数和条件。续读时沿用条件，指纹覆盖完整结构。筛选展示不会改变知识校验范围。

关系提示借鉴 [RAT-SQL 的结构关联表示](https://aclanthology.org/2020.acl-main.677/)，对候选表保留边方向和成组键列。缺少声明时可按完整主键寻找潜在桥表，或从列名、短注释和共享定义的键角色寻找候选。同库和跨库都保留 `reviewed_key_roles` 的术语版本以及单位、时间或粒度差异。只有声明外键标为 verified。路径是局部摘要，缩小候选范围或实时检查相邻表可以继续探索。多步路径的 `edge_profiles` 可按零基路径和步骤索引使用，逐边验证无法证明整条路径的业务粒度。

### 跨来源发现和后续认知

Pi 可以按需加载 [data-exploration](../../dlcs/dbfox_data/backend/commerce/skills/data-exploration/SKILL.md)。Skill 通过已有 [Pi Skills](https://docs.pi.dev/latest/skills) 目录发布，内容适用于数据库、附件和数据集。通用方法包括限定列检查、按目标续读、冲突消解和组合统计。数据库操作仍由各自的工具决定授权和执行范围。程序示例在 Codemode 内复用 Pi 提供的工具，Python 仍通过已授权工作目录和有类型的数据交换进入分析。

`schema_discover` 对二至八个明确选择的来源比较一组线索。每个来源保留自己的代次、修订、字段类型和检索理由，结果中的 query 对应输入 queries 的零基下标。每条查询每源最多取四项。轮流从不同线索选表，每源最多六表、合计最多二十四表。跨来源路径最多六条。来源 ID、schema、表名三部分共同标识端点。检索前后核对目录修订和人工知识变化，已准备文件核对当前句柄。某一来源失效会拒绝整批。核对的是本地目录状态，未在多个业务库上形成一致读快照。发现阶段不会自动拉取业务行或试运行跨库连接。

跨来源测量复用 [会话数据计算](../quality/dataset-compute.md) 的 SQLGlot 名称解析、DuckDB 类型化输入和现有资源授权。Pi 调用 `dataset_compose` 显式选择同会话二至四个文件或捕获窗口。按顺序映射为 s1 到 s4，接受使用全部输入的 SELECT 或两个窗口的有序键列。后者复用同库聚合，要求对应列类型一致。按窗口计算，空键计入未匹配行。保留原始类型有助于避免将文本编号 0007 与数值 7 隐式合并。手写 SQL 仍要自行核对转换、时间基准和粒度。

绑定阶段只冻结输入。用返回的 database_id 调用 `sql_validate(prepared=true)`，重新解析输入与版本，复编译并核对 SQL 摘要，再走原有安全检查、Artifact 和只读执行。这样 Pi 无需传回展开的内部字段和长 SQL。未新增执行器、依赖、迁移或并行目录。代价是需要复制有界窗口和复编译，沿用计算引擎的行数、列数、单元格、字节与语法树预算。长复合键或宽表可能超过预算，可先投影必要列。跨库捕获时刻可能不同。

历史查询、项目观察与业务确认各自保留来源和失效条件。

- **跨会话的项目观察**。通过 [catalog_note](../../dlcs/dbfox_data/backend/catalog_notes.py) 关联到一个当前授权的数据库表。搜索可匹配主题、别名、声明列和结构涉及的物理表名，沿用 Catalog 的词组匹配、候选排序和分页，正文与依据留给按需检查。搜索结果中的 agent_note 和 confirmed_match 相互独立。

- **同会话内的查询线索**。参考 [OpenMetadata 的使用关系](https://docs.open-metadata.org/v1.12.x/how-to-guides/data-discovery/discover)及 [DataHub 的 SQL 解析](https://github.com/datahub-project/datahub/blob/master/docs/lineage/sql_parsing.md)，[QueryContext](../../dlcs/dbfox_data/backend/query_context.py) 从内核已授权的近期 Artifact 中匹配完成运行的查询和执行结果，核对来源、版本和查询指纹。使用 SQLGlot 的作用域解析提取直接物理表、等值连接、分组和度量结构。最多保留三组不同结构和 2,200 字符的条目。保留可回查的结果引用，省略 SQL 原文、谓词值和业务行。不会把 CTE 名当成物理表，也不从校验成功推导已执行。旧查询只提供探索方向。没有建立第二份历史库。
- **项目内明确共享的解释**。通过现有 catalog.review 操作可用 project: 前缀声明非内置实体，如 `project:station`。草案须由人确认并同意分享。两侧实体和键角色集合一致时，即使列名无共同字面，也可以按角色生成候选。键类型、单位、时间基准、粒度和适用范围不同会在路径中标出。候选保留两侧术语和修订。必须实时检查完整解释并验证值域。撤回或过期后不再用它产生候选。Agent 无权自行确认事实。

关联判断参考 [MetricFlow 的实体图](https://docs.getdbt.com/docs/build/join-logic) 和 [RAT-SQL](https://aclanthology.org/2020.acl-main.677/) 对关系的显式处理。项目不要求先建立完整语义层。语义角色、完整主键、角色前缀和桥表是不同来源的线索，不能只靠匹配覆盖率确认身份。跨来源推断始终标记为未验证。实测与边界见[关联实验](../quality/schema-linking.md)。

### 项目观察的使用与修正

在已授权的普通数据库分析中，Pi 可直接使用 `catalog_note`。用户只需提出业务问题。AI 自行规划主题、适用范围和别名，发现可复用的粒度、单位、关联方法或用户更正时决定记录、合并、修订或停用。只读计算和上下文装配本身不写库。模型可以决定跳过，不保证每次都生成笔记。业务定义仍须人工明确确认才会标为已确认，AI 笔记无此依赖。

[CatalogMemory](../../dlcs/dbfox_data/backend/catalog_memory.py) 按当前授权、来源代次和目录修订生成索引。在最近执行结果中核对 SQL 指纹，提取可解析的物理表、分组、等值关联与聚合。候选包含结构、查询输入指纹、结果引用和复查提示，省略谓词值、原始行和笔记正文。自动召回和维护建议都不作为数据证据。以下是 `learning_candidates` 的规划规则。

| 条件 | AI 下一步 |
| --- | --- |
| 当前结构未见过 | `consider_record`，检查原表和同范围知识，判断是否值得沉淀 |
| 同表、分组与连接下存在另一口径 | 当前候选可带 `related.note_id` 和 `differs_in`，供对照仍有效的笔记，旧版结构缺失标记为 `prior_scope_incomplete` |
| 结构和输入指纹相同 | `compare`，按 prior.note_id 核对范围和结果，有新增依据才修订 |
| 结构相同但输入变化或旧版无指纹 | `recheck`，query_input 为 changed 或 unknown，检查查询条件、参数和现有证据 |
| 目录变化或到达复查日期 | `recheck`，重新检查当前结构和数据 |
| 仅在历史结果中多次出现 | `verify_again`，先重新执行验证，不直接附加历史结构 |

同一结构按已校验 SQL、绑定参数和来源代次的指纹分开统计执行次数，优先对照输入相同的笔记。写入时主机用当轮结果及其来源重新核对 structure.query_fingerprint。共享笔记和历史视图隐藏指纹，分析笔记面板在相邻两版均有指纹且不同时提示变化。输入变化可能只是文本差异，输入一致也不能证明底层数据未变。执行新查询只触发对照，明确修订同一主题和范围后才沿声明的依赖传播待复核状态。此机制适用于可解析的受管查询，未覆盖独立脚本或工作区文件变动。

`roles` 保留聚合投影、WHERE、HAVING、QUALIFY 的运算符种类及可直接绑定的列。条件聚合、先筛行再聚合和只对汇总结果筛选会产生不同结构。窗口、子查询或列来源不清的表达式跳过，无法解析的分组不作为全表聚合保存。结构有损，参数、常量和业务解释需另查，即使两个查询结构相同也可能选取不同人群。实现参照 [MetricFlow 对度量和过滤位置的区分](https://github.com/dbt-labs/metricflow/blob/main/metricflow_semantics/specs/metric_spec.py)和 [CHESS 的上下文检索](https://arxiv.org/abs/2405.16755)。项目笔记与可复用程序各自保留适用条件，参见 [Data Formulator 对分析经验的提炼](https://github.com/microsoft/data-formulator/blob/main/py-src/data_formulator/agents/agent_workflow_distill.py)。实际例子见[邮件增量复算](../quality/mail-increment.md)。

[DS-Agent](https://arxiv.org/abs/2402.17453)根据执行反馈重新选择案例，[ExpeL](https://arxiv.org/abs/2308.10144)区分具体经验和可迁移判断。[Data Formulator 的检索实现](https://github.com/microsoft/data-formulator/blob/main/py-src/data_formulator/knowledge/store.py)会利用当前表名。DBFox 在查询成功后用物理输入补充问题文本检索，具体计算留在可编辑的项目程序中。

实际执行的列也能找回没有 SQL 结构的历史观察。只读预览和未匹配到既有方法的当前学习候选，可按参与聚合、分组、筛选和等值连接的物理列关联同表笔记。按共享列数、记录新旧排列，最多返回三条 `related_notes`，使用 `schema_inspect(note_id)` 查看原文。预览仅向本次调用提供线索，不能据此绑定查询证据。来源代次、目录修订、复查日期、撤销均影响召回。

例如订单与退款联合查询后，模型可以记录“店铺和订单号共同定位订单”的适用范围和测量依据。查询过同样的列不足以证明唯一性。附加结构时，准入阶段核验可访问结果、派生关系、来源和结构，写入时继续校验目录和修订。撤销后不再主动推荐重建相同方法。只读、飞书私密上下文或缺少权限时跳过共享写入。示例中的来源版本和修订由当前 schema_inspect 提供。

```json
{
  "action": "record",
  "database_id": "example",
  "resource_version": "1:1",
  "catalog_revision": 4,
  "table": "readings",
  "topic": "测站记录粒度",
  "applies_to": "北区小时报表",
  "finding": {
    "kind": "observation",
    "statement": "同一测站同一小时可能有多条上报记录",
    "basis": "2026 年 11 月按站点和整点分组，复算见 queries/check_grain.sql",
    "aliases": ["重复上报"],
    "columns": ["station_id", "observed_at"]
  }
}
```

记录区分 observation 和 hypothesis。依据是作者陈述，系统只记录调用标识、UTC 时间、来源版本、目录修订、结构指纹和修订关系，未认证脚本或文档内容。修订关系参考 [W3C PROV 的版本派生](https://www.w3.org/TR/prov-dm/#term-revision)。同一来源版本、表、主题和适用范围构成一条版本线，保留大小写。首次写入默认 expected_revision 为零，修正和 retire 要求当前版本。相同内容在同一目录修订重复提交不追加。history 按修订倒序读取，next_before 可传给 before。撤回移除搜索入口，保留历史。表从目录删除时级联删除笔记，重新绑定的来源不继承原授权。

`schema_search` 和 `schema_discover` 的 agent_note 提供 note_id。通过 `schema_inspect`、`dbfox inspect SOURCE TABLE --note-id N` 或 Python `dbfox.inspect(source, table, note_id=n)` 查看。notes_before 续读同一表的其他当前笔记。检索游标在笔记变化后失效。目录刷新或到达 revisit_on 后别名不再参与检索，仍可从原表检查旧观察。inventory_changed、shape_changed、live_columns_match、review_due 分别标出目录变化、目录结构差异、实时列核对和日期状态。结构相同不能证明数据内容未变。核对后可写入新修订。

查表默认只展示笔记索引与结构信息。指定 note_id 才展开原陈述与依据。一个派生判断可以用 `finding.depends_on` 引用同表当前的具体笔记版本。前提修订、撤回或到期后，所有依赖链上的后续判断都标记 premise_changed，退出自动召回和画布候选键。原表仍可查看待复核项。修订结果的 recheck_note_ids 按前提在先的顺序列出受影响的版本，more_affected 表示还有其他项。复核后逐项重新绑定新版本，旧判断不会随着前提恢复自动生效。依赖由作者声明，系统不能从自然语言自动识别遗漏的前提或源表内容变化。

笔记属于项目内该数据库的授权读者。Agent 经已授权的 Data 工具修订，Shell 通道只读。用户从 Catalog 表详情的分析笔记确认撤回，`catalog.withdraw_note` 核对项目、来源、目录、表和具体版本后追加撤回记录。当前没有个人笔记隔离或自动跨源信息流追踪，不能在单源笔记里放入别人无权查看的内容。已导出的文件、会话与备份按各自权限和生命周期管理。目录撤回不会抹除这些副本。

工作区只报告已授权目录下实际存在的 knowledge/、scripts/、queries/ 和 skills/。项目说明、SQL、Python 和方法草稿按需读取。参考 [Agent Skills 渐进加载](https://agentskills.io/specification#progressive-disclosure)，项目文件不会自动成为系统指令。技能加载仍由 Pi 的受信配置控制。没有增加回合结束钩子、后台提取任务或额外模型请求。

### 研究结果如何影响工具设计

[Spider 2.0](https://arxiv.org/abs/2411.07763) 把企业级数据任务放在复杂目录和多步工作流中考察。这里分别测目录候选质量、匿名结构下的工具组合和模型独立选择工具的能力，避免用任一层结果替代最终任务完成率。

1. [目录实验](../quality/catalog-retrieval.md)对比整表文档 BM25、拆词 BM25、字符 TF-IDF 和本地对象级检索。[跨语言复测](../quality/catalog-hybrid.md)比较了多语向量与按表召回。刷新时在同一事务中只为新增或名称、注释变动的对象重建 FTS5 词项。列属性、外键、目录代次仍完整刷新，每次清除本库旧修订的别名。多词检索尾延迟仍高。
2. [原生 Pi 实验](../quality/data-discovery.md)从未知表开始组合检索和键测量，再通过新一轮输入加载 Skill，使用历史线索并发现另一来源的异名列。程序由脚本提供，验证工具和上下文合同。
3. [真实模型实验](../quality/pi-data-model.md)发现可空对象引用容易被本机小模型写成 JSON 字符串。现在用 Pydantic 的 WithJsonSchema 从同一份输入类型展开 profile、left 和 right 的对象声明，省略未用参数。拒绝字符串化对象。多概念查询只返回一条直接路径时，可给出 sql_validate_input 草案。是否选择这条关系、是否值得全量聚合仍由任务决定。最终结果须通过既有执行和引用检查。实测专业链路仍有成本及交付稳定性问题。

### 对话中的表格文件

在对话中添加 CSV、JSON、JSONL、Parquet 或 XLSX。点开附件可查看样本，Agent 可使用同一份已授权附件进行分析。工作簿继续使用工作表和范围工具。其余格式通过 `tabular_file_inspect` 查看字段和有界样本，通过 `tabular_file_prepare` 生成会话内的只读 DuckDB 数据集。已准备的数据只有一张 `main.data`，附带 `__source_row` 原始记录序号。原始附件身份和内容摘要进入 SQL、结果和来源链接，可按当前会话权限回到原件。

CSV 使用带表头的 UTF-8 逗号分隔格式。默认保留文本、前导零和金额原值。计算前在只读 SQL 中显式转换所需字段。JSON/JSONL 支持平铺对象记录和有界类型推断，原始字符串保留。Parquet 按原生字段类型读取，包括定点小数。预览显示字段和有限样本，敏感字段名对应的样本值隐藏。数据准备执行 10 MiB 原件、10 万行、128 列、100 万单元格和 64 MiB 结果文件的预算，格式错误、预算超限或取消时返回失败。 [数据源测试与预算](../roadmap/evidence/data-02.md)

读取附件使用独立 DuckDB 连接，先允许指定附件，再关闭外部访问和扩展加载，锁定配置。准备完成后沿用现有会话数据集存储和清理路径。分析连接以只读模式打开已准备文件，外部读取保持关闭。查询、转换、结果分析和 CSV 导出沿用经校验的 SQL 与 DataFrame 表示。

## 3. SQL 唯一执行链

Pi 有三种结果交付方式。它们复用 Data 的校验、SQL 与安全决定绑定、只读执行和取消机制。只有持久结果进入下面的完整保存流程。

| 入口 | 数据交付 | 生命周期 |
| --- | --- | --- |
| `query_data(database_id, sql)` | 有界预览，行值仅供当次模型观察 | 校验对象只在本次调用中使用。需要批准时转显式校验和执行 |
| `sql_validate` 和 `sql_execute_readonly` | 可引用结果，可继续检视或捕获快照 | 按既有会话与 Artifact 合同保存 |
| Pi Shell 授权后的 `dbfox query` 或 Python 客户端 | Arrow IPC Stream 或 Parquet | 单次命令持有读取授权，普通文件由用户保留 |

```text
model SQL
  → dbfox.data.sql_validate
  → immutable validation Artifact
  → Core generic tool admission / approval
  → dbfox.data.sql_execute_readonly
  → durable Data result + Core Artifact envelope
```

`sql_validate` 使用 Data DLC 的 SQLGlot parser、bound-parameter fingerprint、只读 guardrail 和 provider-specific EXPLAIN/permission probe。执行端只接受验证 Artifact，不接受原始模型 SQL。跨数据库语法是否可用由具体 Data provider 决定，Core 只知道多个 `(kind, id)` 资源已被授权。

结果列名必须唯一；重复别名在读取行之前返回可修复输入错误，要求显式命名，不静默覆盖列值。SQLite 按列位置读取，保留 `x` 与 `X` 等不同列名对应的独立值。

成功校验的 Observation 包含规范查询指纹，供通用进展判定区分不同查询；同一查询仅更换 Artifact ID 不构成新进展。Workbook 白名单采用 DuckDB 原生正则提取与替换，guard 给出可纠正的静态原因，禁止外部文件访问的边界不变。

SQL 校验利用现有 SQLGlot 作用域识别同一个 `SELECT` 在连接后的行上聚合多个来源的情况。
当看到源表各自的度量可能被连接重复时，Data 反馈需要核对连接键的唯一性或先分别聚合。
此提示属于统计口径检查。执行准入仍由 Schema、只读规则、EXPLAIN 和审批判定。

## 4. Result、Snapshot 与 Representation

普通 `dbfox.data.result_view` 是 reference-only Artifact。它保存已经校验的 SQL Artifact、绑定参数、数据库
ResourceRef、generation、查询指纹、原始观察时间和有界摘要，不把完整结果行复制进 Core 或 Data 元数据
库。打开表格、筛选、排序、profile 或导出时，Data DLC 在同一只读安全链上实时重执行来源查询。

用户或 Agent 明确要求冻结值时，Data DLC 创建独立的 `dbfox.data.snapshot` Artifact。Snapshot 才拥有
耐久值，读取时返回 `durable_snapshot`；普通 Result 返回 `live_reexecution`。来源 generation 或指纹变化
时读取必须 fail closed，不能静默改读旧 rows，也不能把快照当作 Result 的 fallback。

`dataset_materialize` 接收已授权的普通 Result Artifact ID。它沿原 SQL Artifact 查回经校验的 SQL、绑定参数和来源版本，重新取数并保留实际值与类型。普通预览校验可能追加 LIMIT。已授权的只读开发或测试来源可在校验时指定 `for_dataset=true`，组合程序使用 `prepared=true`，按原 SELECT 范围分批保存。字段类型混杂或无法无损保存时，工具要求先在 SQL 中显式转换。捕获受 128 列、64 MiB 数据估算、64 MiB 存储和 30 秒预算约束。[计算与预览范围](analysis-flows.md#复核计算范围与粒度)。

Snapshot v2 在 Data 的会话文件索引中记录数据集 ID、列类型、原 Result 和 SQL 引用、来源版本、观察时间、文件摘要、行数、字节数及存储引用。表数据在 Data 私有目录的 DuckDB 文件中，保存至会话删除。同一调用重试复用原快照。发布在文件关闭后由索引写事务登记并替换，启动时回收超过 24 小时的未登记快照文件和暂存导出。Data 私有 schema v6 一次迁移已准备的工作簿和表格文件索引，历史 Snapshot v1 可读。

在会话中可用 `database_id` 经 `sql_validate` 和 `sql_execute_readonly` 查询快照的 `main.data`。快照表格和可视化通过 `dbfox.dataframe.v1` 分页读取同一文件。表格可下载 CSV 或 Parquet，随后在用户授权的工作目录中用 Python 分析。Parquet 保留类型和空值，CSV 按电子表格安全合同转义。

快照 HTTP 读取和导出要求显式会话。授权检查覆盖原来源与当前版本，文件完整性检查覆盖字节数和 SHA-256。DuckDB 查询连接只读，锁定扩展和外部访问配置，只允许 `main.data`、本地 CTE 及列级分析函数。Parquet 导出在初始化时以只读方式打开通过完整性检查的 Data 文件，执行导出查询前锁定外部访问，并只允许该次输出路径。捕获取数复用已有数据库连接、取消和超时边界，物化仅写 Data 私有存储。

### Pi 在项目目录中使用数据

#### 直接读取受管来源

通过 [Pi 命令授权](../../engine/pi_host/program_data.py) 传入明确选择的数据源。命令内可运行以下操作，`SOURCE` 代表本次授权中的 ID 或唯一显示名。

```sh
dbfox sources
dbfox overview SOURCE
dbfox tables SOURCE --name-filter order
dbfox search "客户 订单" --distinct-tables
dbfox search SOURCE "客户 订单"
dbfox discover "客户" "付款" --source SOURCE --source OTHER
dbfox inspect SOURCE orders --structure-only
dbfox inspect SOURCE orders --column amount --column 金额
dbfox query SOURCE --sql-file analysis.sql --output orders.parquet
dbfox query SOURCE --sql-file analysis.sql --format preview
dbfox query SOURCE --sql-file queries/model.sql --params-file scope.json --output run.parquet --receipt run.dbfox.json
dbfox query SOURCE --sql-file - --format arrow
```

有计算环境和数据命令通道时，Pi 读写 SQL 文件会对照本轮成功的 query_data 输入及已完整返回数据流的项目程序 SQL 输入。程序通道关闭后按 UTF-8 输入摘要对照文件字节，保留换行差异。命令读取时去除 UTF-8 BOM，因此带 BOM 的文件可能不匹配。匹配不能证明来源、参数、结果或解释正确。文件操作不会自行执行 SQL。用 `--format preview` 在授权命令中运行原文件，完整消费 Arrow 流后返回列、总行数、截断标记与最多 25 行 JSON 样本。大表优先在源端聚合，保留类型或完整结果用 `--output`。

省略来源时 search 逐个返回本次命令获授权来源的首屏。指定来源后可用 `--cursor` 续读。tables 和 inspect 的游标是 JSON 对象，search 的游标是字符串。Python 可用 `dbfox.search_sources(term)`、`dbfox.iter_search(source, term)` 和 `dbfox.discover(sources, terms)`。程序调用已注册的目录工具，同样受命令授权约束。

最后一条从标准输入读取 UTF-8 SQL，向标准输出交付二进制。调用方必须检查退出码。Windows PowerShell 直接用文件参数避免文本重编码。输出只创建新文件，同目录暂存完成后通过硬链接发布。也可以在 [Python 客户端](../../engine/pi_host/compute/dbfox.py) 中用 `with dbfox.query_arrow(source, sql) as reader` 按批消费，或用 `dbfox.query_file(source, sql, path)` 保存。

可复用 SQL 用 `:name` 占位，`--params-file` 接收 JSON 标量字典。Python 的 `query_arrow` 和 `query_file` 对应 `parameters=`。与已有应用查询共享 SQLGlot 占位符核对、驱动绑定和带参数的查询指纹。值不用于拼接 SQL，不传入凭据。可选的 `--receipt` 用已有 `dbfox.track` 记录项目相对路径的 SQL、参数文件和结果版本。Pi 从目录样本中最多读取六份可见的版本记录，仅接受输入输出均在样本中的声明。对其中的普通 SQL 和 Python 输入做本地字节比对，不会根据声明扩展到样本之外的路径。项目写入、编辑或命令执行后的检查点刷新样本。

`declared_file_links_unverified` 优先展示需复核的关系。program_changed 表示程序内容与声明不同，program_unchecked 表示无法完成核对。若同名上游产物存在于可见记录中，但所有记录的版本都与下游输入不同，则标记 upstream_version_unmatched。复核提示按产物路径和摘要同时匹配，传递到下游的 recheck_upstream。声明由项目文件提供，不能自动撤回 Catalog 笔记。采样遗漏、外部编辑、参数文件和数据内容变化可能无法发现。复用前用 `dbfox check run.dbfox.json` 复核各环节的本地文件，数据库内容和结论仍需独立验证。

完整流从 [单次查询](../../dlcs/dbfox_data/backend/direct_query.py) 获得内存中的 SQL 和安全 Artifact。流式校验保留用户 SQL 的行数语义，预览的自动 LIMIT 不应用于程序流。危险语句、显式列要求、来源范围和数据库超时继续生效。需要确认的读取会显示实际执行 SQL。数据库驱动消费游标，DuckDB 直接交付 Arrow 批次。源 ID、代次与查询指纹写入 Arrow schema 元数据。不同查询不保证在同一事务快照内。

客户端在服务端成功完成前保留流尾。中止、撤权或类型不兼容会导致失败。消费方必须舍弃未完成批次产生的临时结果。动态类型列依赖首批推断，后续类型冲突或首批全空又出现无法表示的值时会失败。建议在源端显式投影、转换或拆分。流式交付不消除数据库端排序、聚合等物化开销。

#### 固定输入与离线复用

项目命令可用 `dbfox query … --output model/current.parquet --replace` 在查询成功后原子替换同路径文件，默认仍拒绝覆盖。并发写入不保证顺序。Python 对应 `dbfox.query_file(..., replace=True)`。

`dbfox reconcile input.parquet model/current.arrow --key site --key id --amount cents` 使用 PyArrow 和 DuckDB 分别按键聚合后全外连接。返回重复键组数、空键行数、未匹配行数、预期内连接行数和可选的逐键金额差异计数。空键不匹配，金额使用整数或 Decimal128，缺失值单列计数。需要核对异常键时加 `--examples 5`。Python 的 `dbfox.reconcile` 还接受 Arrow 表与批读取器。调用方负责对齐类型、期间、口径和单位，并保证来源独立。目录检索中的 agent_note 带适用范围和命中范围数，仍需按 note_id 读原始依据。

通过 `project_resource_search` 查找会话已有输入。工具 `catalog_overview` 的 `dataset` 字段提供行列数和创建时间，并按来源给出附件、工作表、查询结果或程序输入引用。多源 SQL 仍可直接使用 `dataset_compose`。只需要本机程序时，Pi 可以在已授权目录中保留脚本、数据和交付文件。

内置 Data 和 Workspace 同时启用时，Pi 可按需搜索 [dataset_exchange](../../dlcs/dbfox_data/backend/parquet_exchange.py)。每次交换都需要审批。目录必须由本次运行显式授权且版本不变。工具只接受项目根目录内的单个 Parquet 文件名。

- `export` 接受一个已准备文件或已捕获快照的 ID。DuckDB 读取该版完整表，模型拿到文件名、行数、字节数、SHA-256 和来源版本。导出本身不访问源库。`dataset_materialize` 另行捕获时会重跑已准入查询，预览和捕获时刻可能不同。发布依赖文件系统支持硬链接，不覆盖旧文件。撤销授权不会删除已导出的本地副本。
- Python、DuckDB 或其他程序直接使用相对路径。Pi 本机命令沿用当前用户权限及独立确认。DBFox 不向程序提供源库凭据，也不代装解释器或计算库。
- `import` 仅在需要受管 SQL 复用时使用。声明一至四个输入 ID。服务从普通文件复制到私有暂存区，按内容摘要和输入版本发布会话内的 `main.data`。保留父数据授权检查，标记 `external_program_unverified`。文件摘要可以识别输入字节，无法证明外部代码如何执行。后续修改项目文件不会改写快照。

交换文件上限为 64 MiB。导入和画布 Python 输出沿用受管数据集的 128 列、64 MiB 解压后数据估算和 64 MiB 数据库文件预算。超限时拒绝导入，不截断后发布。这些限制不约束 Pi 自己在本机处理的普通文件。

### 既有离线算例

Data 的 `dataset_reconcile` 只接受 `dataset_materialize` 返回的 `database_id` 和
`resource_version`，以及 `record_column`（全局唯一记录键）、`group_column`（分组键）、`value_column`（数值）。
输入快照必须只有这三列，键均为 1–256 字符的非空白文本，数值为整数或定点小数；最多 1 万行。它只计算本次已捕获的
SQL 窗口，不会补读来源表，也不把预览的行数当作全部记录数。用 SQL 先明确粒度、单位和范围。

固定 Python 配方 `deduplicate_sum.v1` 使用原生类型按最小单位整数累加。相同记录键、分组、数值只计一次；
同键冲突、非法类型或合计超过 38 位均拒绝发布。返回的新会话数据集经原 SQL 校验与只读执行链查询 `main.data`。
按 `group_key` 查看原行数 `input_rows`、去重行数 `unique_rows`、重复行数 `duplicate_rows`、
去重后空值数 `missing_values`。已知小计 `known_sum` 不含空值，无已知金额时为 NULL；
完整合计 `total` 只在缺失数为零时给出。空快照不产生汇总行。

来源元数据绑定输入快照的版本、SHA-256、行数、原 SQL 与 Result 引用、查询指纹、配方版本、三列选择及 Python/DuckDB
版本；同一项目会话和来源重复调用复用相同逻辑版本，文件另存 SHA-256。新查得的 Result 携带来源，仍按祖先授权和完整性
重验。没有代码、路径或命令输入，不是通用 Pandas 接口、跨库联合查询或独立发布的 Artifact。旧版读取端不认识新来源类型，
仅在候选版隔离的会话存储验证，不直接替换旧工作区。示例见
[生产工具链回归](../../verification/tests/system/test_dataset_reconcile_flow.py) 和
[配方与失败边界](../../verification/tests/system/test_dataset_reconcile.py)。

Core 只提供通用 Representation（同一 Artifact 的按需结构化表示）路由：

```text
GET  /api/v1/artifacts/{artifactId}/representations
POST /api/v1/artifacts/{artifactId}/representations/{representationType}/read
POST /api/v1/artifacts/{artifactId}/representations/{representationType}/stream
```

Data 为 Result 和 Snapshot 提供公共 `dbfox.dataframe.v1`。分页、排序、筛选、计数和 CSV 导出由同一
Provider 处理；返回值包含 `source_version`、`source_fingerprint`、`original_observed_at`、`read_at`、
`read_id`、`warnings` 和 `notices`。Core 不理解 SQL、列或 DataFrame，也不提供 `/page`、`/chart-data`
等领域特例。

DataFrame 字段优先保留本次 DB-API 查询的原生类型元数据，再使用来源声明或有界值推断；Decimal 值仍无损运输。全局文本搜索通过 SQLGlot 为各列生成文本 CAST，避免混合数值列上的 LIKE 绑定错误；排序和结构化过滤仍使用原生列。

模型只接收有界 Tool Observation 和 Artifact 引用。需要查看更多值时，通过 Data Tool 或
Representation 读取；Conversation、RunItem、Evidence 和前端 Store 都不保存完整 Result rows。
执行反馈中的 `returned_rows` 表示模型收到的预览行数，`row_count` 表示本次有界查询读到的结果行数。
`truncated` 表示这些预览行未覆盖完整查询结果。反馈携带 SQL 校验工件引用，并在长度允许时提供实际执行的 SQL，
供模型核对筛选条件和统计范围。SQL 文本和预览行只随本次工具反馈送入模型。

## 5. 业务指标口径

Agent 可以读取已授权的项目说明和数据来源，核对时间与统计粒度，再经 `sql_validate` →
`sql_execute_readonly` 计算。需要按业务口径解读旧结果时，报告视图保留原查询和依据。
[历史经营目标对比报告](./ecommerce-workspace.md)

## 6. 备份、凭据与生命周期

凭据值由 Core Credential Broker 和 OS 凭据库保护，Data state 只保存 opaque reference。DLC 只能通过窄化 Host service enrollment/resolve 自己的 credential。SQLite backup 使用官方 online backup API；其他 provider 未固定官方、可验证格式前，不增加私有 dump 协议。

SQLite 备份和恢复的复制、完整性校验、checksum 共用 60 秒操作截止时间，在 SQLite progress 与文件处理检查点终止超时任务，失败沿原有 staging 路径清理。恢复先验证隔离目标，再用精确的 connection/resource generation 条件 UPDATE 切换来源；条件不匹配即冲突，不记录成功恢复或复用已提交版本。该预算是协作式检查，不承诺中断阻塞的操作系统调用。

历史 Core Data 表由 Alembic 单向导入 DLC state，验证后删除。迁移代码是唯一允许认识旧表的边界；生产 Core 不提供双写、兼容 API、旧路径 re-export 或 Data fallback。

## 7. 主要实现入口

| 能力 | 入口 |
| --- | --- |
| package contributions | `dlcs/dbfox_data/backend/contributions.py` |
| durable domain state | `dlcs/dbfox_data/backend/store.py` |
| connection/resource | `connection.py`、`database_selection.py`、`resource_kind.py` |
| Catalog | `catalog_reflection.py`、`catalog_index.py`、`catalog_graph.py`、`catalog_tools.py`、`inventory.py`、`key_profile.py` |
| validation/execution | `tools.py`、`sql_admission.py`、`backend/sql/` |
| Result/Snapshot 与 DataFrame | `result_tool.py`、`result_view.py`、`dataset_materialization.py`、`result_analysis.py`、`backend/sql/sql_backed_view.py` |
| backup | `backup.py` |
| Workbench | `workbench.py`、`frontend/` |
| generic Representation dispatch | `engine/representation.py`、`engine/api/agent_results.py` |

## 8. 验证

Data 单元与 package 合同位于 `verification/tests/system/`，真实数据库、网络和 provider 边界位于 `verification/tests/integration/`。跨 Core + Data 的产品闭环测试经过内置模块装配、资源发现、服务端授权和生产 RunLoop。签名包合同由独立用例覆盖。
