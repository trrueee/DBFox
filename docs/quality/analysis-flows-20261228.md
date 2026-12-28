# 分析准备画布与跨源验证

> 文档类型：源码取舍与本地验收
>
> 状态：当前
>
> 最后核验：2026-12-28

使用入口与文件协议见[分析前的数据准备与验证](../architecture/analysis-flows.md)。本次只覆盖 WS-001-A1 的部分工作区链路，未关闭 WS-01 或整体验收。

## 先复算，再解释差异

在 Windows 上用正式 desktop 的 Vite 入口、Chrome 159、隔离的 engine.main 和本地 SQLite 执行。使用 Playwright 操作实际界面，没有替换 Data 操作或 SQL 执行器。以下图片为现场截图。生成额外的键检查和调整缩放前后，界面布局有小幅变化。

- 合成跨店订单。A 店和 B 店都使用单号 01。A 店 30 元对应 10 元与 20 元两条明细，B 店 40 元对应一条。按店和单号直接连接再汇总订单金额，A 店变为 60 元。profile 检出一个被放大的左侧行，check 留下 A、60、30 这一行。用 CodeMirror 改为明细先分组，选择复用快照，运行到 audit，两份来源复用，独立 profile 分支没有重跑，异常归零。另存副本成功。核对交给 Pi 后草稿包含原流程路径，未发送模型。
- 从同一对输入指定左一对右多、paid 与 price，使用[生成的可编辑 SQL](evidence/analysis-flows/reconcile.png)核对空键、重复和两侧金额，得到[零条异常](evidence/analysis-flows/verified.png)。这条检查允许右侧多行，不能发现被相反差异抵消的明细错误。
- 公开数据采用 D. Chen (2015) [UCI Online Retail](https://doi.org/10.24432/C5BW33)，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。使用[既有构建器](../../training/commerce_data.py)拆分、去标识、按千分之一英镑表示的 line_items.parquet。对照本地 sources.json 验证 SHA-256 为 `57c6de3fb7248847dbdabaab48b5fb941b9257ebe668ab19b99829ad6578b2a9`。未执行模型训练。
- 一侧只将 issued_day、units、price_mills 导入 SQLite。按年月统计行数并求 units × price_mills 的有符号合计，保留负数。另一侧用 PyArrow 读取同一 Parquet，Python 整数逐行按年月累计，写入独立 SQLite 对照表。两套算法共享原始数据，能发现计算差异，无法发现原始账单共同存在的错误。
- [实测窗口](evidence/analysis-flows/retailData.png)从 2010-12-01 至 2011-12-09，13 个月份、541,909 行。两侧按月[关联](evidence/analysis-flows/retailJoin.png)后 13 行，全外连接检查缺失月份和金额差异，容差为零，[返回零条反例](evidence/analysis-flows/retailAudit.png)。逐行核对表格两列相等，行数求和为 541,909。Python 合计 9,747,747,934 千分之一英镑。末月只到 9 日，不能按完整自然月解释环比。汇总在源端完成，未把全部明细送入查询窗口。

## 复用和取舍

读取上游仓库树和下列提交的实际实现。版本为检出时的清单或提交标识。只移植 DuckPad 的两个纯图函数，其他项目用于比较实现。

| 源码 | 对本产品的影响 |
| --- | --- |
| [DuckPad 0.32.0](https://github.com/hugues31/duckpad/blob/11971cc62/src/duckpad/graph.py) 及 [materialize](https://github.com/hugues31/duckpad/blob/11971cc62/src/duckpad/materialize.py) | MIT。保留版权和授权正文，适配 reachable、topological 的类型和异常。按输入逆向裁剪，再按波次稳定排序。未引入行级见证列改写，血缘止于节点、输入版本和结果制品。 |
| [Flowfile 0.29.0-alpha.5](https://github.com/Edwardvaneechoud/Flowfile/blob/da3601c33/flowfile_core/flowfile_core/flowfile/flow_node/executor.py) | MIT。区分样本、缓存与执行错误。DBFox 选择按需读快照，避免引入另一套计算进程、凭据传递与缓存目录。 |
| [Duckle DAG](https://github.com/slothflowlabs/duckle/blob/d04542bc3/crates/duckdb-engine/src/plan/graph.rs) 和 [物化事件](https://github.com/slothflowlabs/duckle/blob/d04542bc3/crates/duckdb-engine/src/materialize.rs) | 仓库含 MIT 许可。区分已产出结果和部分失败。保留本地 Data 的 SQL 授权与 SQLite 历史，不嵌 Rust 运行时。 |
| [Amphi CodeGenerator](https://github.com/amphi-ai/amphi-etl/blob/7f9829e3f/jupyterlab-amphi/packages/pipeline-components-manager/src/CodeGenerator.tsx) | ELv2。研究 generateCodeUntil 的依赖收集与变量名处理。没有复制源码。画布直接编辑开放定义及原始程序。 |
| [Apache Hop 2.21.0-SNAPSHOT](https://github.com/apache/hop/blob/897dc7645/engine/src/main/java/org/apache/hop/pipeline/PipelineMeta.java) | Apache-2.0。getTransformFields 区分目标变换。DBFox 使用目录和实际物化字段，避免 JVM 和插件生命周期。 |
| [Dagster ActiveExecution](https://github.com/dagster-io/dagster/blob/23a6e44cd/python_modules/dagster/dagster/_core/execution/plan/active.py) 与 [Mage 0.8.75-dev](https://github.com/mage-ai/mage-ai/blob/b60e69d3a/mage_ai/data_preparation/models/pipeline.py) | Apache-2.0。分清失败、依赖阻塞、可执行和手动复用。保留 Pi 的持续任务，不引入常驻调度服务。 |
| [dbt-core 编译上下文](https://github.com/dbt-labs/dbt-core/blob/b0c589603/crates/dbt-jinja-ctx/src/compile.rs)、[dbt-utils 复合唯一性](https://github.com/dbt-labs/dbt-utils/blob/main/macros/generic_tests/unique_combination_of_columns.sql) | core 检出清单 2.0.11，Apache-2.0。将校验表达为返回异常行的查询。参数绑定使用 SQLGlot 树副本，避免模板和共享解析缓存串值。 |
| [OpenLineage 列模型](https://github.com/OpenLineage/OpenLineage/blob/3db896086/integration/sql/impl/src/lineage.rs) 与 [Hamilton 1.90.0](https://github.com/apache/hamilton/blob/18503a0f3/hamilton/graph.py) | Apache-2.0。区分运行、数据集与列级来源，按目标取上游。没有额外的事件接收端或 Python 模块自动加载。 |
| [Splink 候选阻断](https://github.com/moj-analytical-services/splink/blob/0f7d6296c8/splink/internals/blocking.py) 与 [比较层级](https://github.com/moj-analytical-services/splink/blob/0f7d6296c8/splink/internals/comparison_library.py) | MIT。先约束候选，再测量。目录角色、主键与别名用于提出假设，实际双侧键画像提供证据。未引入隐式模糊匹配或概率实体合并。 |

当前安装的 DuckDB 1.5.6、SQLGlot 30.25.0、PyArrow 25.0.1、XYFlow 12.11.2、CodeMirror View 6.43.8 和 TanStack Query 5.101.4 均来自已有依赖。未修改依赖锁或引入新服务。

## 首次交付的可复查范围

后续 Python 本机执行与 DeepSeek 验收见[数据准备协同验证](shared-preparation.md)。以下记录保留首次验收当时的范围。

- [流程集成](../../verification/tests/bench/test_analysis_flow.py)和 [Pi 输入绑定](../../verification/tests/system/test_workbook_analysis.py) 的 test_compose_windows 使用实际 Data 工具，覆盖复合键、复算、历史、失败阻断、环路、Python 回导与程序摘要变化、单输入和连续参数切换。前端串行运行 ProjectResourceSidebar、ConversationCenter、dockViewComposition 三组测试。测试使用可写的临时目录，以免本机默认临时目录导致 SQLite 建表失败。
- 未验证安装包。Electron 进程在宿主启动前退出，单独查询版本同样返回 0x80000003。未调用 DeepSeek，未验证模型自主完成整条任务。Python 回导检查的是输入与代码摘要、数据类型和结果包，不证明程序实际执行。
