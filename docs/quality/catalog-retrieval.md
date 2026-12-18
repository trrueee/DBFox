# Catalog 检索质量与耗时

> 文档类型：质量验证
>
> 状态：当前
>
> 最后核验：2026-12-17
>
> 适用范围：数据 DLC 的数据库目录召回与排序

Agent 知道几个字段、却不知道目标表时，可以把可能共存的概念放进一条 `schema_search` 查询。以 GitLab 的 `partition_id pipeline_schedule_id` 为例，两列单独都对应多张表，在本次样本中只有 `p_ci_pipelines` 同时具备它们。返回结果中的 `same_table_columns` 表示同表字段共同支持该候选，`related_columns` 最多列出四个关联字段。列可能因名称或注释而命中。使用前应检查表结构、粒度和键，字段共现不能证明表间可连接。

## 结果

使用 [GitLab 的 PostgreSQL 结构快照](https://github.com/gitlabhq/gitlabhq/blob/70867a68ddc5c31aaeda023050e36c67b626a68a/db/structure.sql)，只提取符合脚本格式的简单未加引号标识符，共 1,133 张表、11,701 列。未执行下载的 SQL，未使用业务行。下表中的 Top 1 和 Top 5 统计目标表是否出现在前一个或前五个候选对象中，允许同一张表的多个列占据多个位置。

| 探查任务 | 改动前 Top 1 / Top 5 | 当前 Top 1 / Top 5 | 改动前耗时中位数 / P95 | 当前耗时中位数 / P95 |
| --- | --- | --- | --- | --- |
| 80 对常见列共同定位一张表 | 11 / 28 | 80 / 80 | 1.97 / 10.21 ms | 2.07 / 9.87 ms |
| 80 个表名中间相邻字母换位 | 0 / 0 | 80 / 80 | 0.14 / 1.01 ms | 0.94 / 2.16 ms |

高频单词查询各运行 20 次。`id` 的中位耗时由 34.19 降至 8.25 ms，`project_id` 由 6.92 降至 2.86 ms。环境为 Windows、Python 3.12.7、SQLite 3.45.3，测量分词和内存库上的 [rank](../../dlcs/dbfox_data/backend/catalog_index.py)，不含建库、扫描业务源、知识审核、关系图、Pi 推理或网络开销。基线为本轮加入同表共现、近似拼写和精确查询优化前的本地版本，已具备相同的 FTS5 倒排与表名上下文。基线文件 SHA-256 为 `530ea71b61c502b09fc18055d3dc29e2428d1bf3f8dce7cdb31f7f696d8b9627`，未单独提交。

**外推限制**。这些是根据真实目录构造的机械检索探针，刻意选择了唯一共现和可纠正换位。不能据此估计自然语言问答准确率、无关词误召回率、语义同义词覆盖率或对通用 Pi 的端到端收益。短语包含极常见字段时仍可能需要排序大量结果，SQLite 临时空间及超大目录尾延迟尚未测量。

## 为什么这样排序

- [CHESS](https://arxiv.org/abs/2405.16755) 将相关信息检索与 Schema 选择分开。[SQLite FTS5](https://sqlite.org/fts5.html) 先过滤候选，再在授权范围内按表聚合证据。单列仍需有自身的匹配，只为尚未覆盖的词追加同表支持。每个词只取一处最强支持，宽表不会因反复出现相同词而累计加分。多词查询按表分组，Python 临时对象只保留当前表的命中和全局前 K 项。
- 精确单标识符在相同分数下按 schema、对象名和类型确定顺序。仅当精确项足以占满名额才提前返回，SQLite 复用 Python 的 Unicode 归一化函数。其余情况继续全量评分，避免按字母截断导致候选丢失。
- 参考 [PostgreSQL pg_trgm](https://www.postgresql.org/docs/current/pgtrgm.html) 和 [Elasticsearch 模糊查询](https://www.elastic.co/docs/reference/query-languages/query-dsl/query-dsl-fuzzy-query) 的候选过滤思路。仅在数据库目录常规词法检索无结果、查询为单个拉丁字母与下划线标识符、去分隔符后长度 7 至 64 时，使用两段字母在原索引召回，再由 [difflib.SequenceMatcher](https://docs.python.org/3/library/difflib.html#difflib.SequenceMatcher) 核验。长度差最多 1，相似度至少 0.85，较长字符串至多有一个字符未被匹配块覆盖。该启发式可能误认单复数、缩写或字母移动。`similar_name` 仅提示回查真实名称，不代表已确认的别名。存在字面部分命中时不会触发此检索。
- 现有单机 SQLite 索引同时服务一、二、三字符片段，覆盖两字中文短语。内建 trigram 全文查询无法单独覆盖不足三字符的词。未引入额外服务、模型、原生模糊匹配库或索引迁移。对于无共同字面的概念，仍需要已确认别名或 Agent 提供替代表达。

## 与其他检索表示对照

同一份快照上另做了一次比较。把每张表的名称和列名拼成一篇文档，对照 SQLite 原生 BM25 的两种分词方式和 scikit-learn 的字符 TF-IDF 余弦检索。TF-IDF 取词内 3 至 5 字符片段和对数词频。产品检索仍按表、列对象分别返回。第三组把至少有两个下划线的表名拆开，按逆序组成空格分隔词组，每组 80 项。表格为首位命中数 / 前五命中数。

| 检索表示 | 同表字段 | 相邻换位 | 词序变化 |
| --- | ---: | ---: | ---: |
| BM25，保留下划线 | 54 / 74 | 0 / 0 | 2 / 2 |
| BM25，按下划线分词 | 40 / 63 | 53 / 68 | 73 / 79 |
| 字符 TF-IDF | 25 / 51 | 64 / 76 | 60 / 75 |
| 产品排序，增加整词边界前 | 80 / 80 | 80 / 80 | 65 / 71 |
| 产品排序，增加整词边界后 | 80 / 80 | 80 / 80 | 80 / 80 |

分词 BM25 在词序变化组优于最初实现。产品据此补充 identifier_terms，将空格分隔的独立单词与完整标识符分词比较，保留带下划线的字段整体。改动后在同一批样本上复测，属于针对性回归，不能作为独立留出集结果。

质量与尾延迟存在取舍。在 Python 3.8.20、SQLite 3.50.2、scikit-learn 1.3.2 上，最后一轮词序组的产品查询中位数 2.92 ms、P95 62.87 ms，分词 BM25 为 0.19 和 1.12 ms。保留完整标识符的 BM25 在同表字段组中位数仅 0.14 ms。当前保留产品排序，优先保证可解释的字段位置和准确召回。没有增加另一份索引或 sklearn 运行时依赖。稀疏字符向量不能代表语义嵌入，跨语言和无字面重合任务还缺独立证据。

## 复测

在仓库根目录执行，公开快照只保存到本地。校验原始文件 SHA-256 应为 `28d2c4b432cb0ff926ed99da13c981a7a99be5ac081ff9928bb69d61749e1ebb`。

```powershell
$ddl = Join-Path $env:TEMP 'dbfox-gitlab-70867a68.sql'
curl.exe -fLsS https://raw.githubusercontent.com/gitlabhq/gitlabhq/70867a68ddc5c31aaeda023050e36c67b626a68a/db/structure.sql -o $ddl
Get-FileHash $ddl
python -m verification.tests.system.test_catalog_retrieval $ddl
# 仅比较实验使用另有兼容 scikit-learn 的解释器
python -m verification.tests.system.test_catalog_retrieval $ddl --compare
python -m pytest verification/tests/system/test_catalog_retrieval.py verification/tests/system/test_catalog_context_search.py verification/tests/system/test_catalog_search.py -q
```

[实验入口](../../verification/tests/system/test_catalog_retrieval.py) 固定随机种子 42，先从每列至少出现三次且仅在一张表共现的列对中取样，再从长度至少九、中央可交换两个不同字母且交换后不等于任何现有表名或列名的表中取样。常规 pytest 只使用本地小样本。
