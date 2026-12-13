# INT-01 内置模块装配证据

> 文档类型：实施和验收记录
>
> 状态：当前
>
> 最后核验：2026-12-09
>
> 适用范围：1397a180 基线上的 INT-01 工作树

## 执行批准

项目负责人明确批准先行开发产品需求，并持续按矩阵验收。本轮将 INT-01 的开发前置从 M00 退出中移出，保留 M01 的阶段关闭依赖、原需求与验收条件。

## 实施

原开发启动、Frozen 构建都会读取 Python 的目录清单，Renderer 注册、Vite 文件访问范围使用各自硬编码的同一批源码路径。模块改名或退役时可能只改到一侧，导致后端能力存在但桌面找不到视图。

产品目录清单由 Python 和 Vite 共用。Vite 使用各模块已有 manifest 的 owner 与前端入口，通过官方虚拟模块机制在构建期生成字面量导入，保留按需加载。Sidecar、Worker 与打包继续走现行产品装配。Renderer 继续使用经过鉴权的运行时投影注册贡献。平台权限、已安装包验证、旧数据、公开 SDK 和稳定标识沿用原合同。 [产品清单](../../../engine/product_modules.json) · [Vite 虚拟模块约定](https://vite.dev/guide/api-plugin.html#virtual-modules-convention)

Vite 的 glob 参数需要字面量，因此直接用 JSON 替换其参数无法消除第二份清单。采用现有构建工具的解析接口，生产和测试共享同一个构建插件。它只在构建期读取仓库中的模块清单，包安装和运行时装配无需新增映射层或依赖。 [Vite glob 导入约束](https://vite.dev/guide/features.html#glob-import-caveats) · [PyInstaller 数据文件](https://pyinstaller.org/en/stable/spec-files.html#adding-files-to-the-bundle)

## 验收进展

Windows x64，开发 Python 3.12.7、Frozen Python 3.14.6、Node 24.13.0。验收数据由本地夹具提供，运行目录与用户的产品数据隔离。

| 范围 | 结果 |
| --- | --- |
| 源码与 Windows Frozen Sidecar 的实际 HTTP 验收 | 两种启动方式都在空扩展目录装配 Data、Workspace、Visualization。无效 Token 拒绝，旧安装管理入口返回 410。真实绑定并读取了项目文件，SQLite Schema 同步、只读 SQL 与结果分页通过。重启后恢复同一项目、文件绑定和持久 Run。 |
| 前端注册与真实视图回归 | 装配、Data、Workspace、Visualization 四个 Vitest 文件，最终 30 项通过。包含三项内置视图注册成功与外部包导入函数未被调用的断言。曾有一次文件编辑测试等待保存后预览超时，单独复跑 13 项及完整复跑均通过。 |
| SQL、Workspace、Visualization 和激活接口回归 | `test_agent_dock.py`、`test_cross_source_release_review.py`、`test_dbfox_visualization_dlc_package.py`、`test_dlc_activation_api.py`，33 项通过，1 项外部集成用例未选中。 |
| 工件与执行身份回归 | `test_terminal_transaction.py`、`test_tool_recovery.py`、`test_event_contracts.py`、`test_builtin_registry_contract.py`，29 项通过。 |
| Sidecar 构建和配置 | Frozen 构建与发布来源探针通过，SHA-256 为 `6b2e94612ec710ecd1ab8ca25cd40391f96b7649001d82b642d49f31ba199e8c`。清单入包和 CI 路由回归通过。将构建测试的清理目录限定在夹具内，避免覆盖同时运行的实际打包输出。 |
| 桌面构建 | `npm run build`、`npm run typecheck:test` 和 `npm run lint` 通过。生成了 Electron Host、Renderer 和对应的分块资源。 |
| 打包桌面启动 | Windows x64 未签名应用目录已构建。两次 `smoke-packaged-electron.mjs` 中应用在生成证明之前退出，退出码为 `0x80000003`。当前工作区已有的旧打包程序用同一命令也报相同退出码。待在 Windows Runner 复验视图、样式及资源协议。 |

`INT-001-A1` 的本地运行时和构建证据已取得，干净打包桌面的启动和历史工作面完整验收仍待补齐。INT-01 保持已实现。上述工作树证据尚未经过远端必要检查与独立审查。
