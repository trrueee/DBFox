# Pi 与 Python 目录发现对照

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-12-18

2026-12-18。原有两函数驱动只适合受控消融。新实验让两个全新 Pi 会话使用同一个 Python 3.12 和 sqlite3，允许自由编写程序，第二组额外启用桌面 schema_search 与 schema_inspect。两边保留相同的 Pi 原生能力、项目事实、提示和问题，不给工具使用顺序。300 张合成表都有 subject_id 主键和 20 行，目标为定位 Chins、Pulse 所在的表，核验粒度和内连接行数。预期输出为 `panel_28 panel_16 subject_id 20`。严格文本与观察词项匹配只衡量交付，需要人工复查是否实际核验关联。

只在隔离的测试工程运行。另建临时目录，用 npm install --ignore-scripts 安装 pyodide@0.27.7 与 @deno/win32-x64@2.9.6，将 [sqlite3 模块](https://cdn.jsdelivr.net/pyodide/v0.27.7/full/sqlite3-1.0.0-cp312-cp312-pyodide_2024_0_wasm32.whl) 放入 node_modules/pyodide 并与 pyodide-lock.json 中 SHA256 核对。不要在该目录放入私人数据。Deno 仅授权读取该运行库，关闭交互授权和远程导入，不授予外部进程、网络和写权限。每次重新装入合成库的内存副本，预置只读连接 db。仅测试使用，禁止用于执行用户数据或生产查询。

```powershell
$env:DENO_EXE = "$lab/node_modules/@deno/win32-x64/deno.exe"
.venv/Scripts/python -m verification.testkit.pi_data_model --python-pair "$lab/node_modules/pyodide" --profile "$env:APPDATA/DBFox/local-model.json" --pair-context 12288 --pair-cpu
```

实验机需可写的 TMP 与 TEMP。32K GPU 运行遇到 PTX 编译内存分配失败，CPU 6120 两组均只生成 16 token 空响应。12K CPU 与 Deno 同时驻留时系统可用虚拟内存接近耗尽。上述参数在实验内指定相同的上下文与 CPU，并在调用 Python 时卸载模型，耗时包括重载。每次 Deno 进程有 30 秒超时，测试客户端等待每组最多 300 秒。未修改产品默认行为。

## 结果与限制

本地 Qwen3.5 4B 在 12,288 上下文与上述卸载策略下，专业组 82.34 秒，6 轮共 25,590 token。模型检索 Chins 和 Pulse，检查结构，再检索 participant 和 subject_id。第一次 Python 执行遇到 SQLite 语法错误，第二次观测到内连接 20 行、两侧空键均为 0，最后严格输出预期字符串。该实验不提供产品结果引用，不能证明生产交付链正确。

同次通用组与首次单独补跑均报 LOCAL_MODEL_START_FAILED，未产生模型 token。释放本机资源后使用相同配置添加 `--python-only` 单独复跑通用组。早期未卸载版本两组都在调用 Python 时中断。以下比较采用两组各自首次成功载入模型并开始推理的卸载版样本。

| 组别 | 工具调用 | 返回观察字符 | 已报告 token | 秒 | 交付 |
| --- | --- | ---: | ---: | ---: | --- |
| Pi + Python | 3 次 Python | 33,532 | 8,373 | 49.53 | 第四轮 MODEL_PROVIDER_STREAM_FAILED，无答案 |
| 同上加目录搜索、结构检查 | 3 次目录、2 次 Python | 7,202 | 25,590 | 82.34 | 严格匹配 |

通用组第一次检索未看到命中，之后枚举了表及大量 DDL。紧接着服务流失败，末轮用量为零。仅凭该错误无法确定是否溢出。专业组此次具体收益是将观察集中到候选表，付出了额外调用和声明成本。两次独立运行、失败组计费不完整，不能推断总体正确率、延迟或 token 节省。
