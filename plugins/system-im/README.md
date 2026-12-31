# system-im 即时通讯网关

平台插件通过 `service.system-im:register_platform` 注入适配器。`system-im` 管理连接、路由、群聊存档、媒体、提问和投递。宿主通过 `session.background` 复用主窗口的 `ChatBackend`、会话队列、工具、历史与模型配置。IM 不再创建引擎或工具执行器。

在「系统设置 → 插件设置 → 即时通讯网关」查看各平台的连接状态。「已开启，等待接入平台」表示网关已启动，当前没有注册的平台。安装并启用对应的平台插件后，在该插件设置里配置账号，回到网关确认平台显示「在线」。

## 会话与命令

私聊按平台和用户 ID 绑定，群聊按平台和群 ID 绑定。两种聊天的标识分开保存。一个聊天可以绑定多个宿主会话，当前选择和历史编号顺序在重启后保持。仅查看模型、角色、项目和状态不会生成空的宿主会话。

- `gateway/routes.sqlite3` 记录路由 ID、投递目标、活动时间、入站计数、当前宿主会话 ID 和历史绑定的项目名。新路由从首条消息计数，存量路由从旧值接着计数。切换会话时在同一事务内写入历史绑定和当前选择。
- 首次启动在事务内导入 `gateway/sessions.json`，保留原文件作为升级前的备份。重复聊天沿用旧版最后一条记录的路由 ID，避免跨归属合并。没有宿主 ID 的旧路由在首次对话时新建绑定。导入失败时修复旧索引后可重试。正常升级后不再读写旧文件。
- 消息正文、模型选择、项目、Agent 和工具结果统一由宿主历史管理。后台会话在一批工具全部完成、结果与调用按序配齐后保存中间记录。重启后可继续对话，不自动重放未完成的工具操作。

| 命令 | 作用 |
|---|---|
| `/model`、`/model 供应商`、`/model 供应商 模型` | 可用名称或列表编号。发送 /model 1 2 选择第一家供应商的第二个模型 |
| `/project`、`/project 名称或编号` | 查看项目，切换项目时新建会话并保留模型和角色 |
| `/agent`、`/agent 名称或编号` | 查看和切换角色 |
| `/session`、`/session #编号`、`/session ID前缀` | 列出或切换当前聊天绑定的会话 |
| `/new`、`/reset`、`/clear` | 前两者新建，后者清空当前会话 |
| `/status`、`/stop`、`/help` | 查看状态和用量、停止当前会话及队列、查看帮助 |

生成期间可以回答提问或发送 `/stop`。普通新消息由宿主排队。IM 对单轮附加渠道提示和工具限制，需要桌面交互审批的操作会被拒绝。后台会话可独立于聊天窗口运行，不会切换前台会话。

支持流式回复的平台使用卡片展示进度。微信等非流式平台在生成开始后发送思考提示，20 秒仍未完成时报告耗时和已返回结果的工具次数，之后每隔 60 秒更新，等待用户回答问题时暂停。最终正文单独发送。收到消息至投递完成期间，网关用 `pool.hold_reload()` 延后本服务同一清单下的源码热更新。显式停用、卸载和撤权仍立即生效。

在桌面打开正在运行的 IM 历史时，窗口会核对当前会话和后台归属，读取本轮已生成的文字与工具结果，并继续显示提问、推理和正文。后台执行器仍负责排队、保存和微信投递。切换或关闭旁听窗口不会停止后台任务。点击停止按钮或发送 `/stop` 会向实际执行器发送停止请求。思考提示、等待进度和渠道错误不作为助手回答写入模型上下文。

## 平台与生命周期

`ui/__init__.py` 通过 `pool.inject` 等待依赖，用 `ready.provide` 发布以下服务。双方清单均需显式声明所用完整 ID。用法见[平台开发指南](../../docs/plugins/gateway-platforms.md)和[示例入口](../system-skills/skills/plugin-creator/examples/config-schema-plugin/ui/__init__.py)。

| 服务 | 调用 |
|---|---|
| `service.system-im:register_platform` | `(plugin_name, GatewayPlatformDef)` 返回注销函数，交给注入作用域清理 |
| `service.system-im:platforms`、`service.system-im:sessions` | 读取平台状态、已知投递目标快照 |
| `service.system-im:send` | `(platform, chat_id, content, timeout=30)` 同步投递，返回 `SendResult` |
| `service.system-im:control` | `status`、`start`、`stop`、`set_platform_enabled`、`restart_platform` |
| `service.system-im:group_history` | 获取群消息存档服务 |
| `service.system-im:legacy_controls` | 兼容旧扫码登录页的启停、状态和重建操作 |

设置卡的总开关由 `service_enabled` 保存。首次连接期间展示等待时长，重连按钮在握手期间禁用。平台卸载会撤销定义并断开适配器。IM 卸载会释放订阅、取消未完成的本插件请求并关闭事件循环。旧 `gateways/` 组件和 `platform.*` 可继续使用。新平台只走注入路径，避免同一平台重复注册。
