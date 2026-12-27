# 上下文压缩与项目记忆

> 文档类型：架构说明
>
> 状态：当前
>
> 最后核验：2026-12-28

桌面会话沿用 [Pi 原生压缩](../quality/pi-harness.md)。压缩摘要服务于会话续接。项目知识由[数据模块](data-sql-results.md#项目观察的使用与修正)按当前授权独立检索，压缩和恢复会话都不会自动把摘要写为项目事实。

[历史方案与决策记录](../archive/designs/context-compaction-decision.md)
