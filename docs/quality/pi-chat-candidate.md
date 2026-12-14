# DBFox Pi 聊天入口候选：只读单库

> 文档类型：迁移候选与复核说明
>
> 状态：草案
>
> 最后核验：2026-12-14
>
> 适用范围：源码开发模式，单个显式授权数据库；非生产切换决议

## 从桌面产品入口复核

使用独立检出目录和 Python 3.12 环境，按 requirements-dev.lock 安装依赖。Node ≥22.19。项目根目录执行：

```sh
npm ci --prefix engine/pi_host --ignore-scripts --no-audit --no-fund
python -m verification.testkit.pi_chat_smoke
```

测试启动真实 FastAPI lifespan，使用临时数据库、隔离运行目录及随机本机令牌；通过正式 POST /api/v1/conversations 和 /api/v1/conversations/{id}/inputs 发起，GET 会话快照确认结果。仅以本地脚本替换 ManagedLocalModel 的模型端点。Pi SDK、Responses 流解析、租约、工具注册、SQL 校验、执行、Artifact、Evidence、消息投影均走真实代码。

**实测范围：** 同会话连续两次完成；每次三次模型请求、三次调用、一个结果证据，合计 6000 分。用当前 Run 的 delta 验证“检查”“订单”两段进度，第二问验证第一问答案可见、没有旧工具数据；重复 admission 不会新建 Run。错库、伪造来源、写入请求、断流应失败，静默请求可主动取消；全部用例核对源库字节摘要。失败用例故意产生警告。该程序不是实模型成绩、Windows 实机或 Electron UI 验收，也不单独证明 HTTP SSE 断线续传。

**手工启用：** 独立源码环境设置 DBFOX_PRODUCT_RUNTIME=1、DBFOX_RUNTIME_DIR 指向专用测试目录、DBFOX_PI_CHAT=1，配置已校验的受管本机模型，沿用现有引擎启动方式。不要指向个人资料或生产库，不要让两个进程共用运行目录。模型只可用受管 127.0.0.1 /v1/responses，不能通过输入改为外部服务。会话明确选择一个数据库；支持 queue、cancel_and_replace。测试用例不要求个人模型文件。退出时先完成或取消运行，再移除 DBFOX_PI_CHAT 并重启；有未结束且归属不符的 Run 时拒绝启动，原模式下先处理。

## 执行与数据边界

- 只有 Pi 1.10.0 驱动模型和工具选择。Python 只接受有序回调，每个请求先持久化 Turn；由协调器持有唯一租约，不再调用 console.execute、嵌套 RunLoop 或创建第二个 Run。传输有帧大小、等待时间和取消检查。无静默重试、跨模式重放、无 shell、本地文件工具、自动扩展、MCP 或网络工具。限制工具可见性不是 OS 沙箱。
- 一轮只允许一个实际调用。sql_validate 绑定经准入的当前数据库；sql_execute_readonly 只消费本 Run 校验通过的 SQL 工件，沿用领域二次校验；submit_answer 的结构化引用必须来自这个 Run 在当前授权下真实观察到的公开查询结果，不能以文本标记代替。成功提交后 Pi 必须正常结束，随后 CompletionGate 和 Terminalizer 校验证据并结算。来源绑定不证明自然语言解读正确。
- 上下文使用内存 Session。最近四个已完成的同会话问答，限定相同项目、模型摘要、资源身份和版本及当前证据可见性，最多 4096 UTF-8 字节；不恢复旧 SQL、原始行、工具轨迹、未完成回复或旧引用标记。不额外落盘 Pi 转录。原产品仍按原合同保留问题、回复、必要的 SQL 工件和证据；不是承诺任意模型生成的文本都不含敏感数据。
- 已创建 Turn 的中断不自动发起第二次模型请求或重跑工具。已有审批/澄清策略如要求停下则交还租约，不自动批准；本候选未实现恢复该 Pi 工具栈，重启按失败关闭。不能把安全停止当作完整断点续跑。未开放多库、附件/消息引用、steer、原生持久化 Session、自动压缩或桌面打包。

## [Core Kernel 宪章](../architecture/core-kernel-constitution.md) §6：七项判断

1. 这是替换通用运行时的候选，不宣称已具备正式解冻资格。要验证的正确性问题是同一 Run 不能有两个模型循环、两份 Session 租约或未授权的第二条数据通路。
2. Tool、Operation、Context、Guidance、Completion 和视图贡献能扩展能力，不能替换最外层模型执行归属。把 Pi 注册为当前循环内部的 Tool 会得到两个决策器。
3. 数据模块只掌握查询与授权，不应负责启动全局会话调度器或迁移用户输入。选择点放在应用启动与准入，内核协调器只改执行者类型约束。
4. 内部 AdmittedRunExecutor 既不提 Pi 也不提数据库；产品候选的特定工具名单在内核外。沿用 owner、冻结工具、策略、精确资源版本和调用前复核。遇不一致停止，不自动改用旧链。
5. 临时桥仅处理协议、边界及持久化，未新增双写或并发兼容循环。由迁移负责人根据 request_json.execution_engine、Turn.prompt_version、终态与独立对照实验验收。真实任务及授权恢复等价后移除选择开关和被替代的循环；若引入持久化镜像、能力退化或无明确收益，撤销候选。
6. 不修改 API v2、稳定 HTTP Schema、元数据表、前端事件和现有工件 ID。缺省仍用原运行时。选择标识仅写入显式候选的内部请求。打包模式禁用候选。
7. 复核正式准入、租约、读取、引用、拒绝、取消及默认 Core/API/工具/架构合同回归；独立断进程、跨项目、同库换代和 SSE 需另行验收。真实模型未知任务、Windows 进程隔离、完整 DLC conformance、离线安装、上游许可证与依赖审计均非本次通过项。未批准删除旧执行器。
