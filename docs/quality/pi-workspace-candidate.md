# Pi 工作空间候选：领域技能、连续分析与结果验证

> 文档类型：原桌面 Pi 接入实验
> 状态：草案
> 最后核验：2026-12-15
> 适用范围：旧版可选运行时，未验收中断续作或真实模型任务。新主干见 [V2 研发交接](../../v2/README.md)。

## 面向用户的能力

在明确授权的单个数据库里，从同一个对话执行目录探索、多个独立查询、结果分页核验和有证据的总结。编排由 Pi 驱动。用户可在消息开头选择 `/skill:commerce-analysis`、`/skill:commerce-modeling`、`/skill:commerce-review`、`/skill:commerce-diagnostics` 或 `/skill:commerce-quality`，其后用空格接实际目标。使用 SDK 原生 Skill 发现和命令展开；不是项目文件搜索，不注册 Shell 或通用 read，也不自动发现扩展、项目 Skill。普通问题不加载 Skill；选定的发布内置 Skill 不会扩大数据库权限。模型不必引用系统内部路径。

Pi 可以为互不依赖的工作在一个模型响应提出最多四个工具调用。Python 先记录工具意图，再检查整批工具名、调用标识和显式数据库范围，然后 Pi SDK 按顺序递交；执行前依次复核租约、资源版本和 Result 授权。最终提交单独占一轮。验证工件和查询结果必须来自当前 Run；结果检视和画像用既有 DataFrame 表示，画像是限量样本，不等同全量统计。该候选不引入另一套查询链路，也不允许并发访问绕过授权。

对话上下文在重开后从 DBFox 已完成且仍获授权的问答重建，最多追溯 32 条记录、选入 16 对，UTF-8 上限取模型窗口一半并封顶 32 KiB；这是保守字节预算，不是精确 tokenizer，也不包含原始旧工具转录。候选仍用 Pi 内存 Session；暂不把跨 Run 的原始 Pi JSONL 保存为第二份数据事实。自动压缩会产生额外模型请求，当前入场协议没有独立的压缩 Turn 和计费语义，因此未启用。已中断工具调用仍不自动重放。

## 安装与复核

源代码开发环境先参考 [既有候选说明](./pi-chat-candidate.md)，保留锁文件。明确配置 `DBFOX_PI_CHAT=catalog`、`DBFOX_PI_WORKSPACE=1`、产品模式和专用开发运行目录。挂起任务必须在原工作空间模式下清理后再切换，避免遗留 Run 在不同配置里运行。现有只读和目录候选及正式默认运行时不改配置。

```sh
npm ci --prefix engine/pi_host --ignore-scripts --no-audit --no-fund
node --test verification/testkit/pi_curated_skills.test.mjs
python -m verification.testkit.pi_chat_smoke --workspace
python -m verification.testkit.pi_chat_smoke --catalog
python -m verification.testkit.pi_chat_smoke
```

并行 CI 机器若冷启动争用导致 30 秒探针超时，可显式设置 `DBFOX_PI_SMOKE_WAIT_SECONDS=140` 重跑。该环境变量仅调整测试等待，不修改产品超时或可用性指标。

工作空间复核通过实际 HTTP 会话与输入入口，模型事件来自 loopback 脚本：陌生表结构检索、两条独立 SQL 各自校验执行、查询结果分页和画像、最终来源核对，并验证同一批后一个调用越权时，整批不执行。该复核不衡量模型自主性，不等同于桌面打包验收。

## 上游能力边界

- [Pi 1.10.0 SDK](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/docs/sdk.md)：复用模型、工具注册、配置、内存 Session、ResourceLoader。
- [Pi 1.10.0 Skill 与加载器源代码](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/src/core/resource-loader.ts)：只允许随开发包发布的精确 Skill 路径，并禁止默认发现；[`AgentSession`](https://github.com/earendil-works/pi/blob/v1.10.0/packages/coding-agent/src/core/agent-session.ts) 在显式 `/skill:` 调用展开正文。
- [Pi 1.10.0 Tool 执行源代码](https://github.com/earendil-works/pi/blob/v1.10.0/packages/agent/src/agent-loop.ts)：模型一次可提出多次调用，工具标记 sequential 后整批串行；不额外实现 Agent 循环。工具模式不是沙箱。
- 下一次正式切换验收还需受管真实模型的开放任务和长任务实验，多资源授权、不可明文外泄的跨 Run Session/恢复、独立计费的压缩策略、目标平台隔离与打包。跨源计算、Python、可写目标、MCP 和办公连接不因本页自动开放。
