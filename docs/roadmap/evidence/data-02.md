# DATA-02 结构化文件接入

> 文档类型：实施与验收记录
>
> 状态：当前
>
> 最后核验：2026-12-09
>
> 适用范围：1397a180 基线上的 M02 工作树

## 实现与复用决定

核对了 `7670e346` 的工作簿实现、Host 附件上传与会话授权、Data Store 数据集发布、SQL 校验及 DataFrame 合同。工作簿和新增格式共享同一个文件数据集模型、发布索引、衍生文件位置和清理路径。已有工作簿来源字段、ID、模型载荷和在库记录继续直接读取。表格文件使用其自身的附件格式和内容摘要作为来源，工作簿保持工作表与单元格语义。

使用已锁定的 DuckDB 原生读取器，避免为 CSV、JSON 和 Parquet 建立私有解析器或引入额外依赖。CSV 表头先用标准库 `csv` 核对，读取时保留原文本。JSON 样本推断最多 512 条记录，限制嵌套深度和对象大小，接受平铺列。Parquet 使用自身字段类型。选择该方案保留已有 Excel 范围和十进制规则，并在统一的查询边界进行可追溯转换。DuckDB 原生读取带来的主要风险是文件权限和解码资源占用，因此只允许解析已授权的快照，关闭外部访问和扩展加载，限制工作线程、内存、数据集容量和执行时间。 [CSV 自动检测](https://duckdb.org/docs/1.5/data/csv/auto_detection) · [JSON 读取和有界推断](https://duckdb.org/docs/stable/data/json/loading_json) · [DuckDB 外部访问限制](https://duckdb.org/docs/stable/operations_manual/securing_duckdb/overview)

## 本地验收结果

- `verification/tests/system/test_workbook_product_flow.py` 的 CSV、JSON、JSONL、Parquet 变体通过。经鉴权 HTTP 上传并验证预览会话和版本，经过产品 RunLoop 和隔离 Worker 完成检视、准备、SQL 转换、结果分布和 CSV 导出。数据文件和查询真实，模型决策来自脚本。前导零与定点金额通过断言。
- `verification/tests/system/test_tabular_file.py` 的 12 项通过，覆盖空文件、错误格式、重复表头、嵌套数据、推断窗口之后的字段变化、字节与行数限制、取消、源文件变化、幂等发布和外部文件拒绝。量化 schema 推断与读取预算见源码。
- 三个前端测试文件中的 23 项通过，覆盖真实贡献注册、表格文件类型、预览版本和原始文本渲染，以及现有附件上传和加载器回归。
- 工作簿分析、工作表范围、产品端到端、表格文件限额和 Sidecar 构建回归共 91 项通过。增加 Excel 结果分布和日期格式的断言后，端到端和样式定向复验 7 项通过。Data 领域、工具注册与治理复验共 42 项通过。桌面生产构建、测试代码类型检查及扩展 lint 通过。
- Windows x64 用锁定 Python 3.14.6 打包，Sidecar SHA-256 为 `53601a03b26c0baa07ccd878cf5602b583a6cbf5d8cba2adf83edd4ad711643e`。`node desktop/scripts/smoke-sidecar.mjs` 通过，在实际 Frozen 进程上传并预览 JSONL，核对摘要、前导零和 BIGINT 类型。构建及烟测分别见本地 `.tmp/data-02-frozen-build.log` 和 `reports/product-sidecar-smoke-x86_64-pc-windows-msvc.json`。

DATA-003-A1 与 DOC-002-A1 已通过本地验收。按已批准的本地前置规则，两项验收供 DATA-03 启动。独立审查与正式发布仍按现有合同进行。 [本地前置规则](../roadmap.md) · [需求追踪矩阵](../requirements.yaml)
