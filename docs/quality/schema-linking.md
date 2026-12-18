# 在已找到的表之间发现关联键

> 文档类型：实验与验证
>
> 状态：当前
>
> 最后核验：2026-12-17
>
> 适用范围：桌面 Pi 的 Catalog 关系候选，限已获授权的元数据

## Agent 可以据此做什么

同一来源优先沿反射到的外键导航，列对按约束分组，保留子表到父表方向。历史索引没有分组信息时提示刷新。两个子表共用一个父表可能产生行数放大。多条最短路返回至多两条备选，整体受三条路径的上下文上限约束。这里的 `verified` 仅表示有外键元数据支持，数据质量和业务角色仍需检验。

跨来源时，[关系发现](../../dlcs/dbfox_data/backend/catalog_graph.py)只接受调用方已选中的元数据，不连接来源，不读行。每端由来源 ID、Schema、原表名定位。每步的 `columns` 是有序列对。最多比较 24 张表，输出至多六条路径、4096 字节，全部为 `verified=false`。缺失路径不能排除关系存在。

- 当 `customers.id` 对应 `billingCustomerId` 和 `shipping_customer_id` 时，保留两个角色。复合键需要每一部分都能匹配，允许共享租户列。不同角色前缀的列不能拼成一个键。同一组字段指向多个来源或同一表对有多种选择时，标记 `ambiguous`。标记只覆盖已比较的候选。
- 两组子表列各自匹配不同的父表主键，且并集恰好构成子表完整主键时，给出两步 `bridge_primary_key`。例如成员和团队之间的成员关系表。仍需核实这张表记录的是当前关系还是历史事件。
- 文件没有主键时，可按字段标识符及类型族生成弱候选。兼容下划线、大小写、空格、短标识符注释和部分英文单复数。不把两个裸 `id` 直接相连，不将文本编码自动转为整数。字段注释只参与候选匹配，无法证明含义一致。
- 如果两边具备有效且明确获准共享的人工解释，同一实体的完整键角色可映射到拼写无关的两组列。每表只看最近五条有效解释，要求每个键列唯一对应一个角色。路径保留术语与修订，并在 check_differences 标出两侧单位、时间基准、粒度、适用条件或键类型差异。文本不同只代表需要核对。撤回、过期或目录代次变化会停止采用相应角色。构造的测站样本中，opaque 和 external 经共同的 site 角色形成候选，毫米和厘米差异被标出，撤回一端后该候选消失。见[跨源回归](../../verification/tests/system/test_schema_discover.py)。

先确认角色和粒度，再核对空键、重复、双向未匹配数与连接放大。单库可以用 `sql_validate(profile=...)` 生成聚合，再用 `sql_execute_readonly` 执行校验产物。跨来源应在授权的跨源计算中另行核验重叠和基数。存在多个解释时保留歧义，不自动选择和执行。

## 选择依据

[Cupid](https://www.microsoft.com/en-us/research/publication/generic-schema-matching-with-cupid/) 结合名称与结构，[RAT-SQL](https://aclanthology.org/2020.acl-main.677/) 显式编码表、字段、主外键关系。[Valentine 的匹配器](https://github.com/delftdata/valentine/blob/master/docs/matchers.md)支持组合匹配、实例比较等路线。这里复用项目的标识符规范化、已有外键图和标准库，在完整键、角色一致性和来源边界上补充筛选。通用逐列相似度无法单独保证复合键完整，读取样本或部署模型也超出元数据发现的边界。未新增依赖、独立索引、持久化推断关系或兼容层。

## 隐藏真实外键的对照

给定真实外键的两端表，隐藏外键并赋予两个不同来源 ID，保留主键和列类型。比较直接寻找与父键同名的列，以及在候选中寻找真实的子表列。按每个不同的外键四元组计一次，同一表对有多个角色时重复提问。只统计单列主键、单列外键且非自引用的关系。GitLab 仅提取普通未限定表名、简单标识符、标准 `ALTER TABLE ONLY` 形式的 DDL，列类型取首词。

| 本地样本 | 符合条件的关系 | 同名命中 | 候选包含正确键 | 多个子列备选 | 提议中未找到对应约束 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Chinook SQLite](https://github.com/lerocha/chinook-database) | 10 | 9 | 9 | 0 | 0 / 9 |
| [GitLab structure.sql](https://gitlab.com/gitlab-org/gitlab/-/blob/master/db/structure.sql) | 1772 | 0 | 1294 | 56 | 14 / 1383 |

GitLab 常用 `project_id → projects.id` 这类命名，候选覆盖 73.0%。Chinook 的 `SupportRepId → EmployeeId` 无法仅靠词形还原。GitLab 的 `sentry_project_id` 即使形似项目键，也可能指向外部系统。未找到约束的提议中可能包含未声明关系或提取遗漏。这里已给定表对，不能推算全库检索准确率、真实跨库业务匹配率、Pi 任务完成率或节省的模型成本。桥表、混合角色和匿名文件另外用构造样本验证。

## 复验

在仓库根运行下列命令。[独立实验](../../verification/tests/system/test_schema_linking.py)读取本地副本，缺文件时会跳过相应公开样本。上游分支可能变化，复现上述数字时核对 SHA-256。

```powershell
Get-FileHash .dbfox/catalog-chinook.sqlite, .dbfox/catalog-gitlab.sql
python -m pytest verification/tests/system/test_schema_linking.py verification/tests/system/test_catalog_graph.py -qs --tb=short
```

| 文件 | SHA-256 |
| --- | --- |
| `catalog-chinook.sqlite` | `7651BA378AC2FCD0DFC3C66FB101F7A7EED3BA39A612EC642B96E20702061F15` |
| `catalog-gitlab.sql` | `28D2C4B432CB0FF926ED99DA13C981A7A99BE5AC081FF9928BB69D61749E1EBB` |

## 从跨源候选到实际测量

`python -m verification.testkit.pi_data_codemode --survey` 使用 [UCI 数据准备说明](data-discovery.md) 中的本地数据。一个脚本化 Responses 服务驱动真实 Pi，验证工具组合和证据传递。真实模型选用工具的表现另见 [模型对照](pi-data-model.md)。

第二个 SQLite 来源是合成登记簿，主键为 1、2、−1。跨目录检索给出 invoice_id 和 invoiceId 的未验证关联。Codemode 分别从随机表名的 UCI 发票库和登记簿校验、执行、物化键窗口。前者按键取前十行，后者取三行。随后在同一段脚本内绑定两个快照，校验、执行聚合，引用结果 Artifact。内连接 2 行，左右分别未匹配 8 行和 1 行。两次捕获不能证明来源同时刻一致。工作簿的双列多对多案例用独立的直接 JOIN 核对聚合结果，另验证跨会话、类型冲突、未使用输入和错误绑定均拒绝。

本机复核用临时 Python 3.12 环境，使用仓库已有 SQLGlot 30.25.0、pandas 3.1.2 和 NumPy 2.5.5，其他包由系统环境提供。系统 SQLGlot 30.8.0 缺少现有编译器所需的作用域字段。项目虚拟环境单独运行旧元数据库迁移出现 SQLite 打开文件错误。临时环境里可选的 numexpr、bottleneck 加载有 ABI 告警，未用到这些加速模块。未变更依赖清单与锁文件。
