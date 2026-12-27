# 用键覆盖和单行放大检查关联

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-12-18

2026-12-18。在 [Schema Linking](schema-linking.md) 得到候选后，使用 `sql_validate(profile={left, right})` 或 `dataset_compose` 的两组有序列，再按原流程验证和执行。以下统计只描述本次查询的等值连接。快照只代表捕获窗口。

| 左侧指标 | 能回答的问题 |
| --- | --- |
| `left_matched_distinct_keys / left_distinct_keys` | 不含空值的不同左键中，多少至少有一行命中？分母为零时无可评估的键。 |
| `left_amplified_rows` | 多少左侧原始行在内连接里出现了至少两次？ |
| `left_max_fanout` | 一行左侧数据最多匹配多少右行？完全没有匹配时为零。 |

右侧指标对应使用 `right_` 前缀。高频键会让按行计算的覆盖率看起来很高。回归样例中 100 行有 98 行匹配，但三个不同键只匹配一个。先区分空键、非空且未找到的键、已匹配但多次出现的键，再决定补充连接条件或先聚合。高覆盖本身无法证明两边的业务含义相同。

## 实测与边界

在[本地 UCI 派生数据](data-discovery.md)的两个 Parquet 视图上，使用 [DuckDB 聚合 SQL 生成器](../../dlcs/dbfox_data/backend/key_profile.py) 按 invoice_id 连接 invoices 和 line_items。分别读取这两列，用 Python Counter 独立计数核对。25,900 个不同键全部匹配，25,900 张发票中有 20,059 张在连接结果出现多次，单张最多 1,114 次。反向 541,909 行明细每行只匹配一张发票。这里验证全量视图上的计算语义，没有测模型选择连接的能力。

单库按匹配组聚合两侧频数。[SQLite 排序规则](https://www.sqlite.org/datatype3.html#collating_sequences)允许左右列比较规则不同。右侧先按二进制值拆组计算每行匹配次数，再按右列自身规则统计不同键。同组只有部分行匹配时，键计一次，命中行和放大行按实际数量累计。

跨快照只接受同类型键。DuckDB 先各自聚合，再做一次全外连接，保留空键和双方未匹配行。八列复合键的 SQLGlot 语法树有 459 个节点，在原有 512 节点合同以内。没有放宽工作簿计算限制。

在仓库根运行 `python -m pytest verification/tests/system/test_data_key_profile.py verification/tests/system/test_workbook_analysis.py -q --tb=short`。覆盖 SQLite 正式校验与执行、双列工作簿组合，以及八列含空值、重复键和未匹配行的两条聚合路径对照。未连接外部数据库复验。
