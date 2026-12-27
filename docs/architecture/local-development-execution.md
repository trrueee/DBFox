# Windows 本机开发执行环境

> 文档类型：架构说明
>
> 状态：当前
>
> 最后核验：2026-12-28

桌面通过 [Pi 会话](pi-integration.md) 使用 [Pi 本机工具](pi-runtime.md)。

## 旧路径退出

原有任务由[历史记录接口](../../engine/local_execution/history.py)提供。切换会话时加载对应记录，无需轮询已结束的任务。

[历史方案与决策记录](../archive/designs/local-development-execution.md)
