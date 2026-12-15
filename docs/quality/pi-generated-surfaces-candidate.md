# Pi 工作空间候选：生成与复用交互分析界面

> 文档类型：原桌面 Pi 接入实验
> 状态：草案
> 最后核验：2026-12-15
> 适用范围：原有会话中的成果和快照绑定。新主干见 [V2 研发交接](../../v2/README.md)。

此候选扩展原有的显式开发配置 **DBFOX_PI_CHAT=catalog、DBFOX_PI_WORKSPACE=1**。默认运行时不变。不加载额外工具包，不开放写源库、任意代码或跨资源访问。Visualization DLC 未激活时仍可运行原有只读分析。

在已有对话里，Pi 可以自主组合 SQL、快照、快照分页、保存界面和提交答案。已保存的布局采用 Visualization DLC 的标准 Artifact，在 Workbench 重开时继续使用同一个快照；对话中的临时布局复用原先的声明式组件协议。表格、统计和筛选都是**有界页面**操作，不是全量统计。不新增数据读取端点或 UI 渲染器，不扩展既有跨轮资源授权。

1. SQL 仍走原始验证与只读执行。只有当前 Run 产生和观察、仍属于精确授权版本的 Result 可物化。本 Run 的 Snapshot 必须能追溯到同一个 Result。
2. 保存前必须先用现有 Result 工具观察 Snapshot。提交时用已有结构化 Evidence。暂态界面必须引用确切的 Snapshot 版本和结构化引用序号；已保存界面必须引用普通 Artifact 而不是把布局当成证据。
3. Pi 提交时复用已注册 Artifact 协议验证每个组件和最终图。没有发布第二套协议。实际快照分页、字段和来源依然由现有 Representation 和前端复核。
4. 当前仍没有自动断点续办、跨 Run 生成或真实模型验收；浏览旧答只重放仍获准的文本，不重放旧布局或 Artifact 引用。会话内不支持把尚未验收的 Pi 草稿渲染为已接受的数据交互界面。

本地脚本验证：在锁定依赖的开发环境执行 **DBFOX_PI_SMOKE_WAIT_SECONDS=140 python -m verification.testkit.pi_chat_smoke --genui**。脚本预设局部模型动作，应用真实启动并通过 HTTP 驱动 Pi、目录、SQL、Artifact、系统回执及 Representation。它不能证明模型自主生成质量。正式切换仍须另行验收。
