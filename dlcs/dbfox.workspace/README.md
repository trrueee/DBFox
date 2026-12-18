# DBFox Workspace

状态：当前

工作区负责项目目录绑定、代次撤销、桌面文件操作与可核验引用。通用读写、编辑、检索和命令由 [Pi 本机工具](../../docs/architecture/pi-runtime.md) 执行。DLC 仅注册 file_cite，输入项目相对路径及起止行，生成绑定文件哈希与行范围的证据。旧执行记录只读。

文件快照和文件变更成果通过 `dbfox.workspace.file.v1` Representation 读取内容，
复用既有 Markdown/代码查看组件。默认每次读取 12,000 个 Unicode 字符，offset/limit
均按字符计并返回 next_offset；Tool、operation 与 Representation 共用分页逻辑，检查原始
内容 hash。绑定被撤销、根目录版本变化或文件内容不再一致时明确拒绝读取，
不把最新文件冒充历史快照，也不在 Artifact 中复制整份文件内容。

文件工作台提供“刷新”，同时重新读取文件树和当前文件，并保留 Markdown 查看方式。
分页中发现内容 hash 变化时保留已读前缀、停止继续拼接，显式刷新后从头读取。
取消的旧读取和迟到分页不能覆盖新结果。具体文件身份只来自 Dock 的规范 target，
不再额外缓存路径与绑定；项目文件夹变化后需要从文件树重新选择。
