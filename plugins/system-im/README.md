# system-im 即时通讯网关

平台插件通过 `service.system-im:register_platform` 注入适配器。`system-im` 管理连接、路由、群聊存档、媒体、提问和投递。宿主通过 `session.background` 复用主窗口的 `ChatBackend`、会话队列、工具、历史与模型配置。IM 不再创建引擎或工具执行器。

在「系统设置 → 插件设置 → 即时通讯网关」查看各平台的连接状态。「已开启，等待接入平台」表示网关已启动，当前没有注册的平台。安装并启用对应的平台插件后，在该插件设置里配置账号，回到网关确认平台显示「在线」。

## 会话与命令

私聊按平台和用户、群聊按平台和群 ID 绑定。`gateway/sessions.json` 保存路由和宿主会话 ID 索引。消息、模型选择、项目和 Agent 由宿主历史管理。旧路由没有持久化宿主 ID 时，第一次使用会建立新绑定，不按用户名猜测历史归属。

| 命令 | 作用 |
|---|---|
| `/model`、`/model 供应商`、`/model 供应商 模型` | 可用名称或列表编号。发送 /model 1 2 选择第一家供应商的第二个模型 |
| `/project`、`/project 名称或编号` | 查看项目，切换项目时新建会话并保留模型和角色 |
| `/agent`、`/agent 名称或编号` | 查看和切换角色 |
| `/session`、`/session #编号`、`/session ID前缀` | 列出或切换当前聊天绑定的会话 |
| `/new`、`/reset`、`/clear` | 前两者新建，后者清空当前会话 |
| `/status`、`/stop`、`/help` | 查看状态和用量、停止当前会话及队列、查看帮助 |

生成期间可以回答提问或发送 `/stop`。普通新消息由宿主排队。IM 对单轮附加渠道提示和工具限制，需要桌面交互审批的操作会被拒绝。后台会话需要存活的聊天窗口，不会切换前台会话。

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
