# INT-02 旧扩展退役与历史成果验收

> 文档类型：实施与验收记录
>
> 状态：当前
>
> 最后核验：2026-12-09
>
> 适用范围：本地产品开发和验收

## 执行决定

项目负责人确认只在本地开发验收，逐项推进 70 个必需需求。已用实测验证下游所需合同的前置允许接续开发，原有完整验收和关闭条件仍适用。INT-02 依赖 INT-001-A2。QA-02 可在 GOV-001-A1、GOV-002-A1 与 GOV-003-A1 通过后准备隔离的旧版数据。 [执行路线](../roadmap.md) · [INT-01 证据](int-01.md)

## 实施

从产品清单退出 `dbfox.ecommerce`，在既有退役表登记。Frozen 后端和桌面贡献按同一产品清单装配。历史报告继续走现有成果 API，以原 Artifact Type 和版本读取。桌面只重用同一报告视图的显示代码，点开来源走现有导航和授权。旧包登记、包字节及私有目录保留，隔离验证环境仍可显式运行签名夹具。 [产品清单](../../../engine/product_modules.json) · [历史报告和普通业务文档](../../architecture/ecommerce-workspace.md)

调查了既有退役表、通用历史 Artifact 恢复和前端 View 注册路径。历史工件已存原报告载荷和来源关系，可以直接复用，无需加入迁移 SQL、重复渲染器、新的依赖或数据映射层。保留旧签名 SDK 验证，避免修改其既有调用方和安全边界。产品侧打包烟测覆盖实际可达的 HTTP 410，并保留文件、SQL、Artifact、隔离 Worker 与持久历史验证。 [隔离旧包 API 测试](../../../verification/tests/system/test_dlc_lifecycle_api.py) · [Frozen 烟测](../../../desktop/scripts/smoke-sidecar.mjs)

## 已执行的本地验收

工作树基于 `1397a180`。Windows x64，开发 Python 3.12.7、Frozen Python 3.14.6、Node 24.13.0。数据与运行目录独立。

| 验收 | 实测 |
| --- | --- |
| INT-002-A2 | `pytest` 运行 `test_ecommerce_analysis.py`、`test_system_dlc_bootstrap.py` 和 `test_dlc_lifecycle_api.py`，29 项通过。签名旧版生成 SQLite/XLSX 对比报告，新产品未注册旧工具且保留旧登记，读取到完整原报告。 |
| INT-003-A2 | `node desktop/scripts/smoke-sidecar.mjs` 通过。激活的模块恰为 Data、Workspace、Visualization，列表、检查、安装和 Ecommerce 启停返回 410。绑定文件重启可读，两轮只读 SQL 历史及结果正常。产物清单及烟测结果见新装记录。 |
| INT-004-A2 | 签名旧包与其原贡献 ID 在隔离测试可用。工件和来源关系保持原身份，Frozen Worker 协议和 DataFrame 读取通过。构建、SDK CLI 与签名夹具共 47 项通过。 |
| 桌面 | `npm run build`、`npm run typecheck:test`、`npm run lint` 通过，历史报告、加载器与成果工作面 17 项通过，Electron Main/Preload 49 项通过。 |

INT-004-A1 的身份和运行合同回归包括工具注册、旧工具恢复、事务结算、事件、跨来源与签名装配。履行这些合同的注册、审批、工件 API 和进程监督路径继续由原模块维护。29 项结算、恢复、事件和签名装配用例通过，另有 32 项治理、CI 路由、内置注册和跨源测试通过。真实版本升级核对了 Resource、Artifact 和 DataFrame 的原身份。 [升级记录](int-03.md)

INT-02 已实现，原始整体验收依然覆盖安装和其他稳定身份。INT-03 可从上述三个已验证的本地前置开始。 [新装与升级证据](int-03.md)
