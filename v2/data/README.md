# V2 本地数据工作空间

> 状态：当前
>
> 适用范围：通过 [V2 工作台和 Pi 扩展](../README.md) 读取本机数据、计算、刷新和交付

从仓库根目录安装 Python 3.12 数据依赖。工作台默认使用仓库的 `.venv`，也可把 `DBFOX_PYTHON` 设为准备好的 Python 可执行文件。不要在工作目录保存密码、连接串或模型密钥。工作目录下的 `.dbfox/data/` 会保存业务数据副本、SQL 和 Python 代码、元数据及结果，只适合当前用户信任的本地目录。

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install --require-hashes -r v2/data/requirements.lock
```

## 从接入到复算

1. 在工作目录里选择来源，或输入相对路径。建议为不同来源指定清晰的名称，使用字母开头的标识符。来源名统一为小写。在不同来源之间可以直接用 DuckDB SQL 联查。
2. 使用 `schema_search` 检索物理名称、业务词和电商候选。用 `schema_inspect` 确认列类型、主键、外键和关联线索。仅凭同名字段推断的关系标为 `candidate`，需要自行检查粒度、唯一性及匹配率。`column_profile` 给出空值数、近似不同值数量、范围及高频值。用户可在工作台确认或撤回业务口径。
3. 运行 SQL 产生独立结果。可以用结果标识作为下一次查询中的表名，或者把它加入 Python 输入。单次计算输出新的 Parquet 文件，旧结果可以继续分页和引用。
4. 原文件变化后重新接入，或在工作台明确刷新 SQL 结果。刷新沿 SQL 依赖顺序读取原路径的新内容并重新计算，每个共同上游只执行一次。曾由 Python 生成的输入固定在原版本，Python 代码需要手动检查和运行。新结果记录 `refreshed_from` 和实际输入标识。原结果、应用和已完成的上游步骤单独保留，失败时不会重放整条链。
5. 从工作台选择新文件路径导出整个结果。需要保留原始类型时选 Parquet。CSV、TSV 为带 BOM 的 UTF-8，公式形式的文本加单引号保护。JSONL 每行一个对象。XLSX 使用单张工作表，长整数、定点数与时间输出为文本。超过 Excel 行列或单元格长度限制时选择其他格式。导出禁止覆盖已有文件。

| 来源 | SQL 表名 | 约定 |
| --- | --- | --- |
| CSV、TSV、JSON、JSONL、Parquet | `sales.data` | CSV 和 TSV 首行为表头，DuckDB 推断类型，普通十进制小数按原文小数位数读为 DECIMAL，超出 38 位改用文本 |
| Parquet 文件夹 | `visits.sessions` | 只读取顶层可见的普通 Parquet 文件，每个文件单独成表，表名取文件名去扩展名 |
| SQLite、DuckDB | `shop.orders` | 只读导入普通表。DuckDB 非 main 模式用 `shop."schema.table"` |
| XLSX | `book."订单明细"` | 每张非空工作表取首行作表头，公式仅读缓存值，缺少缓存时可能为空 |

对 CSV 或工作簿中金额、标识、日期的原始精度有要求时，先确认推断类型。科学计数法按浮点处理。源单元格本身使用浮点、缓存缺失或前导零已丢失时，后续计算无法恢复。SQLite 和工作簿中类型混杂的列可能需要先清理。同一来源重新接入内容发生变化时，旧业务词失效，需要用户重新确认。移除来源会取消登记，原文件和既有计算结果保留。历史快照仍占本地空间。

## 真实数据示例

按 [公开数据准备](../../training/README.md) 生成 UCI 数据，用包含 `retail/` 和 `visits/` 的目录作为工作目录。把两个文件夹分别添加为 `retail` 和 `visits`。访问和交易来自不同数据集，彼此没有可关联的顾客键。

```sql
SELECT market, COUNT(DISTINCT invoice_id) AS invoices,
       SUM(units * price_mills) AS signed_mills
FROM retail.invoices
JOIN retail.line_items USING (invoice_id)
GROUP BY market
ORDER BY signed_mills DESC
```

这里保留退单和负单价，按千分之一英镑计。把上一步结果作为唯一 Python 输入，使用 Decimal 计算英镑金额。

```python
from decimal import Decimal

result = next(iter(frames.values())).copy()
result["gbp"] = result["signed_mills"] / Decimal("1000")
print(result.head())
```

`frames` 按结果标识索引，`pd` 为 Pandas。可导入当前解释器中的包或工作目录中的模块。`result` 接受 DataFrame 或 Series，写入时省略索引，需要保留时先调用 `reset_index()`。未赋值时保存终端输出尾部，最多 8192 字节。每次运行使用独立 Python 子进程，上限 300 秒，拥有本机用户权限。程序自行读取的文件和发起的外部操作不在自动血缘中。数据工具不能隔离 Pi Shell 或用户程序。

## 调用与验证

[worker.py](worker.py) 以当前工作目录为根。标准输入逐行读 UTF-8 JSON `{"op":"catalog","args":{}}`，输出 `{ok,value}` 或 `{ok:false,error}`，不开放网络端口。[调用方](../src/data.ts) 管理进程。模型 SQL 先调用 `sql_validate({sql})`，用 DuckDB 语句类型、SQLGlot 查询树及登记表结构检查并保存含版本的不可变请求。执行仅接受 `sql_execute_readonly({validation_artifact_id})`，复核请求摘要及输入版本，在禁用外部访问的 DuckDB 连接中处理 Arrow 数据。导入按来源保存完整 Parquet 快照，重新校验会读取文件摘要，超大库需预留相应空间和时间。当前连接范围为本地文件和数据库。

`result_page` 偏移从 0 起算，默认 100，单页最多 10,000 行。定点数及超出 JSON 安全范围的整数按字符串传输。引用结果前核对 Parquet 摘要。模型只读取预览。工作台操作 `knowledge_set`、`source_remove`、`result_refresh` 和 `result_export` 由用户发起。

在安装仓库开发依赖的环境下，从根目录跑真实子进程验证。缺少 `training/runs/uci/` 时会跳过公开数据复算，其余用例仍可独立运行。

```powershell
.venv/Scripts/python.exe -m pytest v2/data -q --tb=short
```
