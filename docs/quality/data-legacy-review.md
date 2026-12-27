# 数据理解与关系证据复盘

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-12-18
>
> 范围：桌面 Data DLC，在 `b1f51051` 与当前工作树之间核对。另列本地 V2 实验，避免把探索代码当成上线历史。

## 旧实现里值得保留的判断

若两张表都出现一个站点编号，先问它们用的是不是同一套编码、每行表示事件还是某一时刻的快照，再检查连接会丢掉或重复哪些行。这三类问题需要不同证据。

| 问题 | 核对到的既有实现 | 当前复用和边界 |
| --- | --- | --- |
| 词义、单位、粒度来自哪里 | `5cbb2902` 的 [项目知识](../../dlcs/dbfox_data/backend/catalog_knowledge.py)已有提议、确认、历史和版本作用域。`87afe017` 可见 AnalysisContract、跨目录版本继承和检视 | 保留项目、来源代次、目录版本和表的绑定。只有明确共享且未过期的确认项可供检索。纠正、撤回会清除旧检索提示。新目录只允许重新提议，不能自动生效。当前 `project:` 实体能表达项目特有术语。 |
| 关联键由谁声明 | `b1f51051` 的 [反射逻辑](../../dlcs/dbfox_data/backend/catalog_reflection.py)将约束拆成局部列和引用列。不同角色会共享租户列，只按两张表分组会丢失约束边界 | 当前 [Store](../../dlcs/dbfox_data/backend/store.py) 的 v7 保留每个约束的分组。[图检索](../../dlcs/dbfox_data/backend/catalog_graph.py)优先使用声明路径。跨来源可以依项目确认的实体和角色连接不同物理列名，仍需验证适用条件和覆盖率。 |
| 数据实际如何匹配 | 本地未提交的 [V2 实验](../../v2/data/relations.py)先合并相同键的频数，再计算匹配次数。表名推导主键、规范化标识符、排除裸 id 都有参考价值 | 桌面 [键画像](../../dlcs/dbfox_data/backend/key_profile.py)在已有校验链生成聚合查询，保留复合键顺序、空键、重复、两侧未匹配与内连接行数。[跨来源组合](../../dlcs/dbfox_data/backend/dataset_compute.py)复用同一计算语义，避免把 V2 的直接文件读取引入桌面。 |

例如[真实零售样本](data-discovery.md)的发票和明细按键连接后，相对匹配的发票行数放大 20.923 倍。明细的度量仍可能合法，发票级金额直接求和却可能被重复累计。另一组访问样本放大倍数为 1，也无法单凭这个数字证明两个系统约定相同。上面的数字来自既有实验。

## 本轮修正

1. 形状摘要原先将外键平铺。把一条复合约束拆成两条单列约束，即使每个列对都没变，允许的匹配组合也已改变。现在先在每条约束内按列对排序，再对整组排序，保留共享列对出现次数，忽略驱动分配的顺序号。旧的非空平铺外键摘要无法证明分组一致，后续跨目录继承需重新登记。没有外键的摘要保持不变。历史事件不改写。
2. 跨源人工角色原先只比较单位、时间口径、粒度文字、适用条件和键类型。现在直接比较现有分析合同的粒度类别、时间角色、度量规则、分组角色和必需分区。后两项忽略列表顺序。仅一端有合同时标记 `missing_analysis`。结果只追加差异项名称，保留原列对和口径版本，供 Agent 定向检视。没有差异也不自动验证关系。

## 验证

[关系证据回归](../../verification/tests/system/test_catalog_relationship_evidence.py)通过实际 SQLite 表、打包后的 Data 操作与目录刷新，确认同一组列对由两条单列外键改成一条复合外键时拒绝继承，仅交换两条约束的声明顺序时允许生成草稿。另用分析合同对照时间、分区和度量冲突，验证没有将完整合同复制进关系候选。

2026-12-18 在 Windows 本地串行运行以下五个模块，27 项通过。系统临时目录拒绝写入，给测试进程指定仓库内可写临时目录后复测通过。两个修改的源码通过 mypy，源码和新增测试通过 Pyflakes。

```powershell
$env:TEMP = (Resolve-Path .dbfox).Path
$env:TMP = $env:TEMP
python -m pytest verification/tests/system/test_catalog_relationship_evidence.py verification/tests/system/test_catalog_knowledge.py verification/tests/system/test_schema_discover.py verification/tests/system/test_catalog_graph.py verification/tests/system/test_schema_linking.py -q --tb=short
```

## 还缺什么

[历史查询上下文](../../dlcs/dbfox_data/backend/query_context.py)按已完成的 SQL 和结果 Artifact、来源引用和查询指纹复原表、直接等值连接和分组线索。它主动省略表达式、过滤值以及穿过 CTE 的猜测。键画像通过多层 CTE 计算，单靠这些线索不能重建某次实测的连接覆盖率。后续可在既有校验 Artifact 绑定有序画像请求，经结果指纹、来源版本和执行时间核验后按需引用聚合结果。先验证换源、重建快照、过滤范围变化时不会复用错结果。无需维护额外的知识副本，也不能根据一次运行自动确认项目术语。
