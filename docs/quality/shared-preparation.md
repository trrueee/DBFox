# 数据准备协同验证

> 状态：当前
>
> 核验日期：2026-12-28

## 复用边界

- [DuckPad 的图实现](https://github.com/hugues31/duckpad/blob/11971cc62/src/duckpad/graph.py)继续负责目标裁剪与拓扑顺序，沿用已有 MIT 适配和版权声明。[物化实现](https://github.com/hugues31/duckpad/blob/11971cc62/src/duckpad/materialize.py)用于核对中间表和重算范围。DBFox 复用现有会话目录、DuckDB 文件发布和授权链。
- [Flowfile 的节点执行器](https://github.com/Edwardvaneechoud/Flowfile/blob/da3601c33/flowfile_core/flowfile_core/flowfile/flow_node/executor.py)区分节点定义、执行状态与结果位置。[Apache Hop 的 Pipeline](https://github.com/apache/hop/blob/897dc7645/engine/src/main/java/org/apache/hop/pipeline/Pipeline.java)分开准备与启动。这里保留本地依赖顺序执行，状态写入同一份运行报告。
- 研究 KNIME 的 [Arrow 输入](https://github.com/knime-oss/knime-python/blob/dd376f7b684a9f09b42ab88d87796f0551f81b0b/org.knime.python3.scripting.nodes/src/main/python/knime/scripting/io.py)与[脚本输出校验](https://github.com/knime-oss/knime-python/blob/dd376f7b684a9f09b42ab88d87796f0551f81b0b/org.knime.python3.scripting.nodes/src/main/python/knime/scripting/_backend.py)。只参考输入映射和返回表检查，未复制 GPL 代码或引入 Java 运行时。
- 实际依赖为已有 Pi SDK、SQLGlot、DuckDB、PyArrow、Pandas、Polars、SciPy、openpyxl 和前端 XYFlow、CodeMirror、TanStack Query。开放计算环境通过 uv 生成[版本锁](../../engine/pi_host/compute/uv.lock)，本机安装 scikit-learn 1.10.0，不增加 Sidecar 科学计算依赖。

## 产品操作

- [集成验证](../../verification/tests/bench/test_analysis_flow.py)通过正式应用路由创建会话，选择 CSV、Parquet、Excel，核对摘要、重复导入身份和 CSV 下游 SQL。SQLite 订单与明细使用复合键识别重复计数，保留反例后修正再算。安装计算环境时还验证 Python 未确认拒绝、缺列行号、Polars 与 SQL 组合。
- 在正式 React 工作区和真实 Sidecar 中打开公开数据流程，运行到月度对账节点，再添加 Pandas 代码生成相等标记，按布尔字段可视化分组。复用上游后只有 True 一组，合计 9,747,747,934 千分之一英镑。[查看画布](evidence/analysis-flows/grouped.png)。
- 独立固定输入检验使用正式 Pi SDK、项目目录、会话和 HTTP 入口，依次执行、读取、查历史及引用交付。六个节点覆盖两个 SQLite 来源、关联探查、对账、质量检查和 SciPy Theil–Sen 估计。固定输入检验只用于验证接线。首次只返回快照标识导致引用校验失败，补充 query_result 后通过。仍由原交付策略检查本轮公开证据。

## DeepSeek 与 Pi 实战

在独立运行目录调用正式应用的会话输入入口。使用用户指定的兼容网关和 DeepSeek V4 Flash。只提供公开数据、控制账单位、经营问题与所需的可重跑画布成果，工具、程序与判断交给模型选择。目录写入及本机命令经前台确认。未使用个人数据库，未训练模型。

数据来自 [UCI Online Retail](https://doi.org/10.24432/C5BW33)，D. Chen，2015，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。沿用[此前的去标识及整数金额处理](analysis-flows-20261228.md)。一库有 541,909 行明细和 25,900 张发票，另一库按月记录从原始明细独立累加的有符号金额。控制账与明细共享数据来源，金额相等无法排除上游共同错误。

本次分析的业务问题是近期增长能否持续、哪些市场或商品值得优先关注。

首版流程把发票和明细直接取到工作台，两边分别达到 1,000 行窗口。连接检查发现反例。模型把明细关联、清洗和分组移入源库，又用小查询找出嵌套 SELECT 星号被拒绝的问题。修正后 13 个节点全部完成，13 个月金额对账和键检查分别返回零行。市场分支得到 38 行，商品分支按模型选择的条件筛出 153 行。模型区分负数、零价、大额冲销和不完整月份，进一步核对 12 月同窗口并调整优先级条件。这些商品定义和分层阈值属于本次分析假设，未写为产品默认规则。

两次完整运行后，第一次模型请求在等待临时文件清理确认期间失去会话租约，未完成最终答复。保留工作目录与运行记录，通过同一会话的新用户输入继续。模型自主选择局部重跑市场、商品、按月复核、键检查和差异检查。新一轮查询使用新证据，未重放待确认命令。

续接后的 DeepSeek 已通过 submit_answer 提交带引用的答复。从原会话进入正式 Dock，打开 Pi 完整运行的历史，复用 market_priority 后，来源和下游各复用 38 行。[同一会话复用结果](evidence/analysis-flows/sharedresume.png)。

复核发现，模型把发票集中度解释成客户集中度。为此在流程结果中加入 SQLGlot 提取的明确分组字段，包含中间 CTE 和上游 SQL。展示的是语法证据，不替代业务确认。把疑问交回原会话后，DeepSeek 重新执行市场分支，查看实际样本，编辑同一文件并更正解释。正式工作区随后重跑全部节点，[可见 inv_rev 按 market、invoice_id 分组](evidence/analysis-flows/confirmed.png)。荷兰前五张发票占近期合格商品销售额 59.1%，不能推断有五位客户。取消金额占比带符号，不能直接解释为退货率。

模型文字中的金额单位仍需独立核算。英国 2011 年 9 至 11 月的合格商品销售额为 3,078,968,980 个千分之一英镑，折合 3,078,968.98 英镑。模型给出的“3,078.97 万 mills”数量级错误。相较同年 6 至 8 月增长 74.5%，无法排除季节性或推断利润增长。

## 复用这次分析

[下载可检查的流程定义](evidence/analysis-flows/analysis.flow.json)。此文件来自实战，去掉本机资源标识，统一取消金额和发票集中度措辞，将月度核对改为双向全外关联以暴露任一侧缺月。它保留了业务假设与阈值，使用前应按任务审查。未内置到产品菜单。

把文件放入已绑定项目目录并打开。在 src_ledger 选择含 ledger(period, expected) 的控制账库。在任一 orders 来源选择包含 invoices(invoice_id, market, cancelled, known_buyer) 和 line_items(invoice_id, sku, units, price_mills, issued_day) 的订单库，按提示重绑其他同源节点。示例要求上文所述 UCI 拆分、ISO 日期、整数金额和取消标记。使用其他数据需相应调整查询。重新绑定并检查口径后再保存或运行。

已通过正式 Data DLC 接口将示例重新绑定到两份测试库，从画布完整成功的记录继续运行。7 个节点复用已有结果，6 个节点重新执行。双向核对返回 13 个月，每月均匹配，控制账合计 9,747,747,934 个千分之一英镑。键检查和对账差异均为零行。

## 运行边界

当前窗口最多 1,000 行。大库分析需在源端先汇总。受管数据集受字节、行、列和血缘深度约束。Python 节点在独立进程中运行，仍具备当前用户权限。确认不证明程序无副作用，输入和输出会短暂落到私有 Parquet 文件。文件更新需要重新导入。当前流程直接数据库来源沿用只读 dev/test SQLite，前台 Pi 使用已绑定且授权的项目目录。实测界面为 Chrome 加载正式工作区，Electron 安装包未验收。
