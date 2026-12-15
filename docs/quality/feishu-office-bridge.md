# 飞书双向协作候选

> 文档类型：原桌面候选验证
> 状态：草案
> 最后核验：2026-12-15
> 适用范围：飞书伴随进程与会话联调。新主干见 [V2 研发交接](../../v2/README.md)。

新增可选择运行的源代码 sidecar 伴随进程：授权的飞书一对一文本消息进入专用 DBFox 会话，读取该 Run 的最终答复后回复原消息。重复投递不创建新任务；服务重启后继续检查已提交的 Run，不能替模型恢复自身执行。主动任务是运营者明确配置的周期任务，不由飞书消息或模型创建。

## 复用与边界

- [飞书官方 Python SDK](https://github.com/larksuite/oapi-sdk-python/tree/v2_main) 负责可信长连接事件分派和 IM API 调用，不开放公共 webhook；采用 [Reply](https://open.feishu.cn/document/server-side-sdk/im-v1/message/reply) 和 [Send](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/create) 接口。普通 CLI 不能替代长期运行的消息接收器。
- Pi [SDK](https://docs.pi.dev/latest/sdk) 提供 Agent 会话接口；办公桥不另建模型循环，不直接调用 Pi、不更换默认运行时。提交和读取统一走 DBFox 已有 Conversation API；Run 的授权、审批、上下文和持久化仍以 DBFox 为准。
- 明确授权租户、发送者 open_id、私聊 chat_id 和专用 DBFox session；拒绝群聊、机器人和非文本。不复用敏感会话，不自动批准、不自动扩大资源权限。请把绑定视为授权向该私聊发送专用会话的最终答案；限制专用会话资源访问权限，禁止绑定具有不可外发数据的会话。审批和澄清在原工作台完成。
- SQLite 只存桥接任务和投递进度，不复制 DBFox 会话历史；私有保存，待提交的原文进入本地 SQLite。定时任务配置变更或撤销后不再发送旧任务；已经被 DBFox 接收的 Run 不会自动取消。每个状态文件只允许运行单个周期 worker。仅短时同 UUID 重试投递；无法确认时保留待检查状态，不承诺端到端 exactly-once。
- 待完成：真正租户/沙箱飞书联调，桌面打包与独立服务凭据、文档/表格权限和成果链接、会话澄清回传、卡片在实际租户的验收、按事件触发的分发配置及服务运维。当前不处理附件、不主动联系未配置的人员、不上传文档或代码。

## 运行

开发模式运行 DBFox，创建专用已配置模型会话。在飞书企业自建应用中启用机器人，添加长连接事件 `im.message.receive_v1` 与相应私聊接收、机器人发信权限。请先确认租户、测试用户与会话数据范围、应用发布状态，然后在独立进程环境注入 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 和现有开发 Sidecar 的 `DBFOX_ENGINE_TOKEN`，不要写入源码或 JSON。依赖使用已有 DBFox 环境的 httpx，另为该可选进程安装官方 `lark-oapi`。不修改冻结桌面 Sidecar 的来源协议。

```json
{
  "sidecar": "http://127.0.0.1:18625",
  "model": {"credential_id":"saved_vault_reference","name":"configured_model"},
  "bindings": [{"tenant":"tenant_key","sender":"ou_test","chat":"oc_test","session":"session_test"}],
  "schedules": []
}
```

`python -m engineering.office private-config.json private-office-state.sqlite3`

使用 DBFox 的受管本地模型时省略 model；否则在本地配置中填写 DBFox 已保存凭据的引用 ID，而不是 API 密钥。可选 api_base 由运营者配置，飞书消息不能改变模型或端点。

定时项需要显式配置 `name`、`binding_index`、`text`、`first_unix`、`period_seconds`（最短 60 秒）。初次任务允许按最近应执行时刻补跑最多一次，而不是批量追赶。停止时先关闭进程；删除配置并重启会撤销未送任务。测试命令：`python -m unittest discover -s verification/tests/office -v`，以模拟 Sidecar HTTP 与飞书发送确认验证，不代表真实租户或真实模型验收。

## 可选成果卡片与回到原工作台

Host 配置显式设置 `"result_cards": true` 才启用。该开关不创建任务，不扩大既有私聊授权。完成的 DBFox Run 以[飞书卡片 JSON 2.0](https://open.feishu.cn/document/feishu-cards/card-json-v2-breaking-changes-release-notes)展示最终答案（最多 3500 字符）、成果/证据引用数量，不另行外发底稿、表数据、证据内容、ID 或公开链接。关闭卡片转发不等于阻止用户另行复制答案。

- 两种固定操作：检查依据、整理交接要点。使用[飞书卡片回调](https://open.feishu.cn/document/feishu-cards/configuring-card-interactions)时，管理员需在应用中另外订阅 `card.action.trigger` 并用批准的测试租户验收，可先不启用。
- 如果按钮事件没有送达，直接回复该卡片 `/dbfox evidence` 或 `/dbfox handoff`。此路径使用飞书正式[回复 parent_id](https://open.feishu.cn/document/server-docs/im-v1/message/intro)和既有长连接消息事件；不依赖另外部署 webhook。[官方 SDK WS 实现](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/ws/client.py)会丢弃旧 CARD 类型帧，不能把注册回调视为跨租户可用保证。仍需真实测试租户对按钮和回复分别联调。
- 卡片与发布它的 DBFox Run 绑定。三十分钟内，只有绑定的同租户、同私聊、同 open_id 能对已确认发出的原卡片提交一次操作。回复和回调共用去重；旧卡、其他聊天、他人、自由命令、未知动作一律不进入模型。处理时重新按同一会话和 Run 查询成果并比对最终答案与成果版本；变更或失效则拒绝执行。请求只附加仍属于原 Run 的公开呈现成果引用，不能批准、不做对外分享。票据不包含资源权限或 Sidecar 凭据。
- 验证：`python -m pytest -q verification/tests/system/test_feishu_office_sidecar.py verification/tests/office`。本地集成通过真实 localhost TCP、真实 FastAPI 鉴权和会话持久化；飞书传输和模型产出由本地测试替身模拟。冻结桌面、真实模型、飞书生产协议、Docs/Sheets 公网权限均未验收。
