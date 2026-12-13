# INT-03 本地新装与升级证据

> 文档类型：实施与验收记录
>
> 状态：当前
>
> 最后核验：2026-12-09
>
> 适用范围：1397a180 基线上的 M01 工作树

Windows x64 使用锁定的 Python 3.14.6 重新构建 Frozen Sidecar。构建成功，运行时清单、构建来源和发布约束均通过本地探针。该次 Sidecar SHA-256 为 `71dc19ee050ea679ba90d6cc67cac8d9de0393f5e00b148cd613a17534f5c86f`，对应数据源合同增量以前的 M01 工作树。 [当前 Frozen 复验](data-01.md)

`node desktop/scripts/smoke-sidecar.mjs` 新建隔离运行目录并启动实际二进制，验证空扩展存储加载三项内置模块、两轮只读 SQL 与 DataFrame、文件绑定和重启读回、短期 Token、隔离 Worker 及旧安装入口拒绝。机器结果在本地忽略目录 `reports/product-sidecar-smoke-x86_64-pc-windows-msvc.json`。 [验证脚本](../../../desktop/scripts/smoke-sidecar.mjs)

## 1.0.4 副本升级和回滚

本机已存的旧 Windows 应用目录提供 1.0.4 Sidecar 和同套 `system-dlcs` 资源。内嵌来源是 `d7f45a8be4a1992039f00e9e058d0e62d629e906`，工作树标记为 dirty，Sidecar SHA-256 为 `6ad11d500d01601c53f93c124f94c60d86a37621a5474eec1e63cabd0a27a2b0`。它作为明确版本的本地比较基线。

1. 用旧 Sidecar 启动隔离目录，通过 Workspace 绑定并读取文件、通过 Data 查询真实 SQLite，保存项目、Run、Artifact 和结果。停止旧进程后先记录 SQLite 完整性和 Alembic head，再复制数据目录供升级和回滚。
2. 用当前 Sidecar 打开升级副本，Alembic head 从 `1a7bf08d53c2` 迁移到 `3de6847f51b2`。重新读取同一项目文件、原 Run、原 Artifact 全部载荷和原结果，三项内置模块正常启用，旧已安装扩展没有进入产品。
3. 用旧 Sidecar 打开未经升级的备份，恢复同一文件和查询历史，Alembic head 为 `1a7bf08d53c2`。三个阶段均通过 `PRAGMA integrity_check`、`PRAGMA foreign_key_check` 和单 head 检查。

本地隔离日志位于 `.tmp/int-03-upgrade-40ffd1979abb/`。`test_workspace_data_migration.py` 和 `test_data_dlc_state_migration.py` 共 3 项通过，另覆盖重复执行与冲突拒绝。回滚方式是恢复备份后启动旧版。

最终 DATA-01 工作树重新通过 Frozen 烟测，并以 SHA-256 为 `9b5ea6fe9e94fab3653b27ceafa5d3dd0943a2b8033eb8e2401383ec0abb6457` 的实际二进制重复上述 1.0.4 升级与回滚，记录在 `.tmp/int-03-upgrade-24f306372032/`。新的隔离元数据库通过 `python -m alembic upgrade head` 和 `python -m alembic check`，迁移测试和 Data、Workspace 状态迁移共 43 项通过。 [数据源复验](data-01.md)

## 打包 Electron 阻塞

Electron 43.8.7 应用目录构建成功，`node desktop/scripts/smoke-packaged-electron.mjs` 在本机退出 `0x80000003`，未生成 Preload、Engine 或资源协议启动证明。上一构建和更早的本机应用此前也以同一退出码退出。缺少正式签名安装、Windows GUI 证明及 macOS/Linux 实测。QA-004-A2 和 QA-003-A2 的本地运行合同通过，QA-004-A1 继续开放。按已批准规则，DATA-01 可使用 QA-004-A2 作为本地实施前置。 [先行范围](int-02.md) · [发布验证矩阵](../../quality/release-validation-matrix.md)
