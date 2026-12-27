# 跨语言目录检索与增量刷新

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-12-18

2026-12-18，沿用[固定问题与公开快照](catalog-exploration.md)。每题检查前五项包含哪些预选表。目标集只代表一条调查路径，十题均为开发样本。

## 词项和表的选择

桌面 Pi 的 schema_search 和 schema_discover 新增可选参数 `distinct_tables=true`。先在每个来源、每个查询内按 schema 和表分组，选该表最强命中，再截取前几项。同表其他列仍能贡献共现证据。拼写建议、项目已确认别名和列命中也按表竞争。多个问题可能各自找到同一张表的不同列。默认仍按对象检索，适合定位同表多列。

探索模式对完整英文片段尝试有限的单复数变化，返回 `possible_inflection` 和 `term_variants`。单个纯英文下划线标识符同时保留原名、长度至少三的分段。例如模型猜测 music_genre 时可找到 Genre 及 Track.GenreId，猜 ticket_id 时不会用 id 召回几乎所有表。英文词尾不总是语法标记，命中需回查。Pi 的 data-exploration 技能说明如何同时查用户原词与目录语言的候选词。没有在工具内部调用翻译服务。

| 方法 | Chinook 覆盖 / 11 | GitLab 覆盖 / 9 | 十题找全 |
| --- | ---: | ---: | ---: |
| 中文原问 FTS5 | 0 | 0 | 0 |
| 英文问句 FTS5 | 1 | 1 | 0 |
| 人工英文提示词，按对象 | 5 | 5 | 2 |
| 同样提示词，按表去重，加入词形之前 | 5 | 6 | 3 |
| 同样提示词，按表去重，加词形 | 5 | 7 | 4 |
| 模型盲选英文词，按对象 | 2 | 0 | 0 |
| 模型盲选英文词，按表去重、词形及分段 | 8 | 1 | 2 |
| 中文原问 E5 表名 | 9 | 0 | 3 |
| 中文原问 E5 表名和列 | 8 | 0 | 2 |
| 英文问句 E5 表名 | 8 | 1 | 2 |
| 英文问句 E5 表名和列 | 10 | 0 | 4 |
| 模型盲选词探索与中文 E5 表名合并 | 10 | 1 | 4 |
| 模型盲选词探索与中文 E5 表名和列合并 | 8 | 1 | 2 |

人工提示词每个词取前五项，轮流取结果，前两种按表方案还在合并时按表去重。新模式能从 vulnerability 找到 vulnerabilities。这里多次检索且人工选词，不能归因为模型自主发现。保留常规对象排序时，GitLab 每组 80 项的字段共现、换位拼写、调整词序均为首项命中。

另一次本地 Qwen3.5 4B 仅看十条中文问题，每问允许提出四个以内的英文检索词，没有提供数据库名称、结构、人工词或目标。实验进程使用 CPU、4096 上下文、关闭思考，按数组输出，耗时 13.31 秒，生成 84 token。原输出冻结在 [BLIND](../../verification/testkit/catalog_exploration.py) 并用上面相同的交错方式复算。只有按表和词形时覆盖 3 项，加入分段后覆盖 9 项。该调整在看到输出后进行，属于开发集结果。GitLab 五题均出现候选，仅命中一张目标表，空结果减少很容易掩盖误召回。该实验不经 Pi，真实工具选择另见 [Pi 与 Python](pi-python-pair.md)。

## 为什么保留两种检索粒度

混合实验取模型盲选词探索、中文向量各自的前五表，用倒数排名融合。每个来源贡献 `1 / (60 + 名次)`，名次从 1 开始，未入选记零，同分保留词项结果优先。表名向量带来的额外两项覆盖都来自 Chinook。GitLab 仍只有 1/9，暂未在桌面默认启用向量模型。部署前还需在独立问题、更多来源和不同目录规模上评估误召回。

[CHESS](https://arxiv.org/abs/2405.16755) 分开处理检索和结构选择。[Elasticsearch 的分组源码](https://github.com/elastic/elasticsearch/blob/main/server/src/main/java/org/elasticsearch/search/collapse/CollapseBuilder.java)把分组字段作为显式配置。[DataHub 检索源码](https://github.com/datahub-project/datahub/blob/master/metadata-io/src/main/java/com/linkedin/metadata/search/elasticsearch/query/request/SearchRequestHandler.java)将查询构造与实体检索配置结合。这里用已有物理身份与 SQLite 分组顺序。宽表不再独占一页，代价是可能隐藏同表的第二个重要字段。工作簿只有一张 data 表，宜使用默认模式。

向量实验按 [E5 模型卡](https://huggingface.co/intfloat/multilingual-e5-small)加入 query 和 passage 前缀，拆分驼峰及下划线，按掩码平均池化、归一化，穷举余弦排序。每表一个向量，最长 512 个模型词元，长表可能漏掉末列。GitLab 1,133 表的向量本体占 1,740,288 字节。四线程 CPU 首次完整实验中带字段编码约 12 秒。小库本身只有 11 张表，前五已接近一半。大库里 security_findings 可以符合问句字面含义，却没有找回预选的 vulnerabilities。不据此排除其他模型、领域释义或混合排序，也没有把模型或新依赖放入产品。

## 刷新成本

通过打包 Data DLC 的 store.replace_catalog 输入 GitLab 1,133 表、11,701 列，只填名称。首次写入 0.450 秒，原样刷新 0.200 秒，改首列注释 0.186 秒，随后原样刷新 0.193 秒。清空后重建用了 0.481 秒，清空本身另耗 1.212 秒。这些是单机单次墙钟读数，未计源库反射。索引按对象更新，目录仍完整枚举，类型、外键等信息完整重写。删除整库仍会触发大量 FTS5 删除。

[打包测试](../../verification/tests/system/test_catalog_search.py)用禁止删除稳定列索引的触发器核对复用，变动表注释、列注释、字段类型及顺序，移除旧表和旧列，核对命中及外键完整性。既有别名按修订失效，另见[历史画像](query-context.md)和[键覆盖](key-coverage.md)。

## 复验

沿用固定快照。向量实验单独使用带 numpy、onnxruntime、tokenizers 的本机研究环境。从 [Xenova 固定版本](https://huggingface.co/Xenova/multilingual-e5-small/tree/761b726dd34fb83930e26aab4e9ac3899aa1fa78) 取 tokenizer.json 和 onnx/model_quantized.onnx，放在同一目录。脚本校验两者的 SHA-256，只使用公开表列名。内存紧张时与本地生成模型分开运行。

```powershell
python -X utf8 -m verification.testkit.catalog_exploration
python -X utf8 -m verification.testkit.catalog_e5 $modelDir
python -m verification.tests.system.test_catalog_retrieval .dbfox/catalog-pinned.sql
```
