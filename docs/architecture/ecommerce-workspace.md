# 可选电商分析能力

> 文档类型：领域架构说明
>
> 状态：当前
>
> 最后核验：2026-11-23

DBFox 的使用入口是打开项目文件夹、按需连接数据库、开始对话。电商课题是可选领域能力的
验收背景，不改变这个入口，不要求用户先配置经营系统、指标目录或固定步骤。
通用交互见[项目、对话与 Dock](./workbench-content.md)。

## 保留的实现

`dbfox.ecommerce` 0.5.0 只有一个无状态的 `compare_targets` 工具和一个经营结果 Artifact View。
工具由现有 Registry/Tool Runtime 调用，消费两份已授权的 `dbfox.dataframe.v1` 来源，执行
确定性的金额、粒度和质量检查，形成不可变报告。模型负责组合已有能力，不负责计算金额。

| 所有者 | 职责 |
| --- | --- |
| Core / Tool Runtime | 唯一 RunLoop、授权、审批、Invocation、结算、Artifact 和 Evidence |
| Data DLC | 数据库、工作簿、Catalog、SQL Validate → 校验 Artifact → 只读执行、Representation |
| Ecommerce DLC | 受限比较输入、Decimal 金额计算、质量问题、最多 50 项差异发现与报告视图 |
| Workspace / Dock | 项目文件、内容查看、来源导航和用户反馈 |

领域工具不导入 Data 私有 Store，不读取其数据库，不另建 SQL 链，不持久化全量输入数据。
两侧最多读取 500 行，超出、截断、无效金额、重复维度及不兼容的期间或币种必须明确拒绝或阻断。
调用方声明的期间和币种不等于逐行核验，报告保留对应限制。来源关系不授予资源权限。

## 删除的未发布设计

已移除固定经营工作台、五步执行计划、手工字段配置表单、指标审批/版本 Store、
项目指标 Resource，以及为这些页面增加的 Data 手工汇总/工作簿导入接口。
同时移除仅为前端串联这些操作而新增的跨 DLC `invokeOn` / `composable` 合同。
不为被否决的未发布功能维持兼容层、空入口或迁移分支。

新报告不再包含指标配置版本字段；该 DLC 未发布，旧验收目录不原地升级为产品数据。
通用的会话资源发现、来源证明和历史工件导航修正仍保留，分别由原有权威模块负责。

## 当前验证与限制

测试使用合成 SQLite 订单与真实 XLSX 目标，经签名包安装、生产 RunLoop、Data 隔离 Worker、
唯一 SQL 校验执行链准备来源，再由生产 RunLoop 调用领域比较工具。模型决策由 Scripted
Provider 提供；这证明组合合同，不证明真实 Qwen 的业务任务完成率。

不宣称已实现完整经营指标体系、经营总览、办公文件、飞书同步或经营复盘。
以后确有需求时，领域规则仍落在 DLC；通用文件和交互能力继续复用工作台，避免重建固定向导。
实际检查见[领域验证记录](../quality/ecommerce-verification.md)。

金额复用 Python 标准库 [Decimal](https://docs.python.org/3.14/library/decimal.html)，
未引入依赖、工作流框架、第二套 Agent 或业务配置数据库。
