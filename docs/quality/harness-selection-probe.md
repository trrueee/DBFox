# DBFox 通用 Agent 与工具选型实测

> 文档类型：质量与选型证据
>
> 状态：草案
>
> 最后核验：2026-12-13
>
> 适用范围：Windows 本机隔离原型，未变更生产 Kernel

## 决策

下一次产品验证只用 Pi Coding Agent SDK，与现有 DBFox 对照。采用完整 SDK，避免从 pi-agent-core 重建工具、上下文管理和会话体验。暂不迁移生产，不再并行开发 Codex 适配器。若独立终端成为首要需求，或 Pi 需要自行重建通用工具集，再复议 Codex。

目标是减少长期自研工作。Pi 允许直接选择工具、接入自定义工具、拦截调用、获取编辑差异。Codex 的长命令会话有优势，但本次自定义工具依赖实验性接口，当前模型配置也没有提供独立补丁工具。两者均未测试真实模型的自主规划、纠错和长程记忆，不能据此判定智能水平。

## 环境与方法

Windows，Node 24.13.0，@earendil-works/pi-coding-agent 1.10.0（MIT，要求 Node ≥22.19），codex-cli 0.177.4（Apache-2.0）。Pi 在隔离目录用 npm 禁用安装脚本后新增 121 个包。许可证、传递依赖审计、离线打包和 Electron 进程兼容仍需在产品准入时验证。

参考 [Pi SDK](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/sdk.md)、[Pi 扩展](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md)、[Codex App Server](https://developers.openai.com/codex/app-server/)、[Codex 仓库](https://github.com/openai/codex)、[现有选型约束](../roadmap/implementation-reuse-audit.md)。

本地 Responses 模拟服务逐次发出原生函数调用，检查下一次请求是否带回工具输出。两端使用等价动作，各自按实际工具参数发送。Pi 用内存 Session，Codex 用 ephemeral Thread。未使用真实模型、用户凭据或业务数据。自定义 db_probe 只作用于固定测试库，复用 [DirectBench](../../verification/bench/capabilities/dbfox_data/direct/runtime.py) 的建库和 Operation 调用。该实验只证明能接入真实目录操作，未走完整生产 Tool Runtime 审批、事件与 Artifact 链。

## 结果与复核条件

| 检查 | Pi | Codex |
| --- | --- | --- |
| 读取三行 alpha、beta、gamma，仅将中间行改为 delta，PowerShell 复核 | read、edit、powershell 成功，收到 diff 和 patch | exec_command 经审批成功，当前自定义 Provider 未暴露 apply_patch，直接调用返回 unsupported call，改用 PowerShell 后通过 |
| 同一轮调用 catalog.tables | customTools 返回 customers、orders | dynamicTools 和 item/tool/call 返回相同表名 |
| 拒绝修改 | tool_call 拒绝 edit，原字节不变，下一步仍可查目录 | 命令拒绝能回传模型，未验证补丁审批 |
| 目录和搜索 | ls、write、grep 通过。环境中的 rg 来自 Codex 安装目录，find 因缺少 fd 失败 | 未单测 |
| 长命令 | 内置 PowerShell 支持输出回调和取消，未验证交互会话 | 非 TTY 运行 13 秒命令，约 10 秒取得会话 ID，经 write_stdin 空输入读到结束标记和退出码 0。TTY 启动报 Windows 错误 5，原因未定位 |

隔离 TEMP/TMP 后 Codex SQLite 状态库可启动。脚本指定动作，实验中也出现工具失败后模型脚本仍返回完成的情况。验收应核对文件字节、命令退出码和结果引用，不能只看 turn completed。

现有实现对照，在独立临时目录运行以下命令，47 项通过、5 项跳过、1 项 Starlette 弃用警告。该结果属于 DBFox 现有实现。

```powershell
python -m pytest verification/tests/system/test_local_execution.py verification/tests/system/test_workspace_mutation_safety.py -q --tb=line --show-capture=no -m "not e2e and not integration and not real_llm"
```

## 产品边界与退出条件

- Pi 负责通用决策、工具选择、上下文整理和模型回合。保留上游实现，避免复制 SDK 或长期维护分叉。由隔离进程承载，React 只消费产品事件。
- DBFox 保留 Project、授权代次、审批、SQL 校验工件、只读执行、结果引用、Evidence、Artifact 和工作台。生产数据工具必须通过现有注册和执行策略。授权变更后即使上游仍持有旧上下文，也必须拒绝失效资源。
- 普通文件工具优先复用上游。受管文件必须验证目录范围、当前哈希、原子写入和撤权。工具钩子只能阻止单次调用，不能替代进程隔离。终端与文件必须服从同一授权；未满足时不能向模型开放无约束 shell。先用现有 [本地任务历史](../../engine/local_execution/history.py) 验证长命令、标准输入、取消和重连，避免新建终端服务。
- DBFox SQLite 是产品会话、运行、成果和事件的耐久事实源。验证从已有事实恢复 Pi 上下文，不同步两套会话。一个 Run 只有一个循环。旧成果按现有 ID 打开。
- 工作区保留自然语言、可编辑成果、证据回跳和选区追问。业务样本仅用于测评，不写进 Core，也不预设调用顺序。

下一步用同一真实模型、预算和陌生数据，对照文件纠错、跨源核对、重开后修改成果三项任务，各重复三次。记录正确率、人工救援、重复调用、耗时和成本。样本仅用于筛选。先验证干净机器离线搜索、审批拒绝、撤权、取消、进程重启和非幂等操作不重放。若需再写一套循环或持久化镜像，停止迁移。只有任务表现有明确收益、权限与恢复合同通过后才按 [Core 宪章](../architecture/core-kernel-constitution.md) 提交正式解冻决策及旧实现退出方案。
