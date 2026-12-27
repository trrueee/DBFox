# 从业务问题发现数据

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-12-18

## 结论

在无中文注释的英文目录中，本次 10 条中文问题全部返回空。把问题改写成英文句子，前五个候选只覆盖 20 个预选表中的 2 个。人工拆成两三个英文业务词后，修改后的排序覆盖 10 个，只有两题找全预选表。用户直接提问到可用数据上下文之间仍有明显缺口。

## 实验

[探查脚本](../../verification/testkit/catalog_exploration.py)读取本地 [Chinook 音乐商店示例库](schema-linking.md)（11 表、64 列）和 [GitLab 快照](catalog-retrieval.md)（1,133 表、11,701 列）。只将表列名送进现有 SQLite 索引，调用产品 catalog_index.rank。没有使用模型、外部网络、领域词典或给表补注释。Chinook 提供真实可计算的示例行，GitLab 只有公开结构，不能从结构推断线上数据。

每题先指定一条值得调查的路径，把相关表作为目标。目标也可能有替代方案。每次从表和列合并排名中取前五个对象，列命中计入所属表。人工拆词时每条查询各取五项，按轮次交错，去重后最多保留五项。多查询消耗更多检索工作，模拟了有人代为选择英文术语的情况。此处没有走最终工具合并、外键扩展或知识注入，不等价于 Pi 自主选词和完成任务的能力。

| 数据集与查询 | 改动前覆盖 | 改动后覆盖 | 改动前找全 | 改动后找全 |
| --- | ---: | ---: | ---: | ---: |
| Chinook 中文原问 | 0/11 | 0/11 | 0/5 | 0/5 |
| Chinook 英文问题 | 1/11 | 1/11 | 0/5 | 0/5 |
| Chinook 英文业务词 | 5/11 | 5/11 | 1/5 | 1/5 |
| GitLab 中文原问 | 0/9 | 0/9 | 0/5 | 0/5 |
| GitLab 英文问题 | 0/9 | 1/9 | 0/5 | 0/5 |
| GitLab 英文业务词 | 1/9 | 5/9 | 0/5 | 1/5 |

## 改动和取舍

旧排序会把句子里的 in 当成 Invoice 的局部证据，多个同分对象按字典序截断，容易让排在前面的宽表占满结果。保留既有 FTS5 召回和精确层级，多词查询中一两个字母的英文词只匹配独立片段，长词的局部重合降权。同等证据的部分匹配按最长命中词在限定名称中的占比加不足 1 分，避免反转更强的整数证据。单独查询短词仍支持子串。短缩写嵌在未分隔的长名称中时可能漏召回。

沿用[原有检索比较](catalog-retrieval.md)的实现，未引入词干库、新索引或维护业务别名。对照原先的标识符共现、错拼和词序交换三组各 80 项，复测各组 Top 1 仍为 80/80。以上自然语言题用于发现和修复问题，在同题复测，只是回归证据。

- “哪些自动化任务拖慢了交付流水线？”以 job、build、pipeline 分查，旧结果集中于设置项和引用字段，新结果前五包含 p_ci_builds 与 p_ci_pipelines。需继续核对执行状态、重试及并发关系才可分析耗时。
- “生产发布失败集中在哪些环境？”英文问句曾只命中 application_settings，改后 deployments 进入前三，但 environments 仍漏掉。基于已命中的 environment_id 检查外键是下一步。不能只依靠相似名称。
- “畅销歌曲是不是也更常被收进歌单？”人工用 sales、song、playlist 找到 PlaylistTrack，漏掉 InvoiceLine。即使补齐表，直接按曲目连接也会把 2,240 条明细扩为 5,572 行，去重后仍是 2,240 条。分别按曲目统计售出量和覆盖歌单数，保留零销量曲目，再讨论相关性。歌单收录不等于实际播放。
- “哪些音频格式更占存储空间？”audio、format、size 全部落空。后续应验证已确认的项目释义、单位信息及模型候选词能否帮助定位 MediaType 和 Track.Bytes，并将跨语言样本独立留出。

## 复验

在仓库根准备上述链接所列哈希的 `.dbfox/catalog-chinook.sqlite` 与 `.dbfox/catalog-pinned.sql`。脚本先检查两个来源各自的摘要，GitLab 只读取未加引号的简单标识符。打印每个问题、查询词、命中项和缺失表。

```powershell
python -X utf8 -m verification.testkit.catalog_exploration
python -m verification.tests.system.test_catalog_retrieval .dbfox/catalog-pinned.sql
python -m pytest verification/tests/system/test_catalog_retrieval.py verification/tests/system/test_catalog_context_search.py verification/tests/system/test_catalog_search.py -q
```
