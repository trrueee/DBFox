# DBFox 桌面 Pi Harness 验证

> 文档类型：运行验证
>
> 状态：当前
>
> 最后核验：2026-12-17
>
> 适用范围：桌面产品 Pi 执行链路

[正式入口](../../engine/main.py) 固定创建 [PiHarness](../../engine/pi_host/bridge.py)。[Pi SDK 1.10.0](../../engine/pi_host/host.mjs) 在独立 Node 进程内执行。桌面保留项目授权、SQL 校验与只读执行、审批、证据和 SQLite 投影。Pi 原生 read 仅开放已安装的技能文件。项目文件、命令和浏览器操作经受控工具执行。旧 Python 循环只供历史回归测试使用。

## 复验

在仓库根目录安装锁定的 Python 依赖，使用 Node.js 22.19 或更高版本运行以下命令。

```powershell
npm ci --prefix engine/pi_host --ignore-scripts
python -m verification.testkit.pi_chat_smoke
python -m verification.testkit.pi_restart_gate --interrupt
```

- 本机 Qwen 通过 OpenAI Chat 兼容端点与 FastAPI 对话接口完成两次请求。先计算 23 加 19，再根据上轮结果加 5，最终复测依次返回 `{result: 42}` 和 `{result: 47}`。中间一次复测只输出了模拟工具调用的文本，未执行该文本。补充普通对话指引后数值正确，但模型仍未严格遵循只输出数字的格式。测试使用隔离元数据库和无认证的本机推理服务，凭据库使用测试占位值。
- 上述两条 Python 命令使用本地脚本提供 Responses 流。Pi SDK、SQLite 查询、校验 Artifact、证据与会话恢复实际运行。覆盖技能展开、SSE 增量、重复提交、断线和取消。
- 重启测试累计 21 次模型请求和 4 次 SQL 执行。查询后强制中断测试 Sidecar，等待租约过期后恢复，额外模型请求和 SQL 执行均为 0。已完成的原始证据可重新打开。
- 表格转换、跨源查询、工作区命令审批与文件编辑经 Pi 执行。

## Windows x64 候选基线

2026-12-17 在 Windows 上以 Python 3.14.6、Node 24.13.0 和 Electron 43.8.7 完成前端生产构建、Sidecar 冻结及发布合同检查，生成本地未签名 NSIS 安装包。首次解包约 20 秒。桌面进程握手上限调整为 60 秒，后续首次建库与健康检查上限为 90 秒。

- 冻结后的 dbfox-engine.exe 在新建目录中运行，通过正式 HTTP API 创建项目、对话并发送输入。临时凭据使用系统凭据库，测试结束后撤销。Pi 向本机 Responses 测试服务实际发出一次请求，接收流式回答，桌面接口返回 completed。该测试验证打包路径，无外部模型推理。
- DBFox-1.0.5-win-x64.exe 的 SHA-256 为 `F2A949FB27031FCF365FE78C0DC8E73E1EF16BEB8D90C869A360375EAC84F532`。构建后和 win-unpacked 内的 Sidecar 哈希一致，均为 `D0E771BF94FA699482B8BB3A42C609C020C7438C1927E83DF8BDE3384415CA4E`。产物在本地 .dbfox/accept/release-electron 下，不提交二进制。
- 使用 7-Zip 读取 NSIS 内嵌归档时提示归档后还有数据。解出全部 27 个文件后逐个核对 SHA-256，均与 win-unpacked 一致。此步骤只验证安装载荷。
- 在 desktop 目录运行 npm run test:electron，16 个测试文件的 49 项主进程测试通过。npm run test:sidecar 在全新临时目录通过冻结 Worker 握手、身份验证、Catalog、只读查询、结果 Artifact、表格附件预览、工作区文件重载及重启恢复。机器报告保存在本地 reports/product-sidecar-smoke-x86_64-pc-windows-msvc.json。
- 在当前命令环境，打包应用未产生 DBFOX_ELECTRON_HOST_READY，原版 Electron 运行 --version 也以 0x80000003 退出。尚未确认根因。安装后首启及渲染器验收待完成。从仓库根目录进入 .dbfox/accept 后运行 node ../../desktop/scripts/smoke-packaged-electron.mjs 可复验本次解包应用。
- 本机独立 Edge 测试在 Playwright 连接临时浏览器时超时，未进入 Agent 执行阶段。浏览器实机流程仍待验证。
