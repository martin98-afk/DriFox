# 注册会话运行时

在清单中声明 `"components": {"agent_runtimes": true}`，在 `agent_runtimes/driver.py` 注册提供者。提供者可以同时服务多个会话，每次发送创建独立的执行实例。公开契约见 `drifox_zero.sdk` 的 `SessionRuntimeProvider`、`RuntimeSession` 和 `RuntimeServices`。

```python
class Example:
    id = "example"
    label = "示例运行时"
    native_tools = ()

    def create_session(self, config, services):
        from .session import Session

        return Session(config, services)


def register(registry):
    registry.register(Example())
```

实现 `Session.start()`、`interrupt()` 和 `dispose()`。启动必须迅速返回，插件管理线程、进程或异步任务，负责模型请求顺序、工具批次、重试、Hook 和停止。中断时终止正在执行的操作，释放时清理资源。结束时在 finally 调用一次 `services.close(error)`，成功传空串。执行开始后不切换内核重跑。

- 配置包含 `session_id`、`turn_id`、`cwd`、`messages`、`tools`、`native`、`temporary` 和会话私有的 `state`。工具定义采用函数名、描述和参数 schema。延迟工具名由主会话的 `deferred` 提供。只可使用本次授权的工具，不能缓存跨轮次的 services。
- 运行时可以使用自己的模型服务，也可以调用 `services.complete(messages, tools)` 获得单次推理结果。返回 retry 时由插件决定是否继续。调用 `services.model_info()` 获取模型标识、上下文预算和输出上限。模型服务直接发送实时增量，运行时只需提交一次完整 assistant 事件。
- 通过 `services.emit(event)` 上报 thinking、reasoning、delta、assistant 和 result。流式文本放在 text 中。assistant 的 calls 按顺序提供 id、name、arguments，每次调用必须配对一个带 id、ok 和 text 的 result，拒绝或失败也要配对。宿主负责历史、投影、事件分发和审批归属。CLI、Qt 和 Web 共用全局会话，按会话 ID 订阅并回应提问与审批。
- 插件可实现 `prepare_input(prepare)`，安排调用 `prepare(("UserPromptSubmit", "PreUserMessage", "PostUserMessage"))`。在推理前后通过 `services.hook` 调度 PreAssistantMessage 和 PostAssistantMessage。调用工具前先报 assistant，再调用 `services.hook("PreToolUse", {"id": cid})`，尊重 blocked 和 target。只有 native 集合中的目标可以经 `services.authorize(cid, name, args)` 取得一次许可后由插件执行。其余调用通过 `services.invoke(cid, name, args)` 转给 Python、MCP 等工具提供者。执行后调用 PostToolUse，按返回内容回传结果。原生执行需要遵守沙箱、角色和工作目录限制。第三方同名工具沿用其注册实现。
- 通过 `services.cancelled()` 检查取消，`services.pending()` 领取会话排队消息与 Hook 输出。完成或取消时由运行时触发 Stop，运行时限制续轮次数。审批、提问、取消和新输入均按会话隔离。
