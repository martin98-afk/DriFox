# 会话归属、订阅与交接

先在清单中只声明需要的 ID。UI 入口用对应的 UI 能力，工具优先使用 `tool_ctx["capabilities"]`。无上下文时从 `app.plugins.sdk` 导入 `caps_for`，显式传插件名和 surface。能力缺失要降级或说明，禁止直接访问后端、团队管理器、信号或全局宿主。

## 定时任务与后台进度

- `window_id` 定位窗口，`session_id` 归属业务状态。请求按 `request_id` 关联，单个工具调用按 `call_id` 关联。发起时捕获标识，异步结束时不要重新读取前台会话。
- 按会话保存任务，界面实例按 `(window_id, session_id)` 隔离。切走保留后台状态，`session_removed` 只清理对应会话。卸载时停止定时器、取消任务并释放订阅。
- UI 声明 `session.lifecycle` 后可按下面的方式绑定。回调接收事件名、窗口 ID、会话 ID、事件数据。窗口变化时调用句柄的 `refresh`，停止时调用 `close`。

```python
from app.plugins.sdk import caps_for


def start_monitor(plugin_name, callback):
    factory = caps_for("session.lifecycle", plugin=plugin_name, surface="ui")
    api = factory() if factory else None
    if not api:
        return None
    handle = api["subscribe"](callback)
    handle["refresh"]()
    return handle
```

- `api["status"](session_id, window_id)` 返回空字典时不要向当前窗口补发。发送另需 `session.send`，调用 `send(text, window_id=wid, expected_session_id=sid, mode="queue")`。`skip` 在忙或已有队列时跳过，`hook` 在流式期间注入当前轮，空闲时按普通发送处理。接受入队不代表执行完成。
- 历史列表用 `session.history` 的 `message_window(session_id, limit=..., before_index=...)`，按稳定 ID 定位时传 `message_around_id`，找不到就提示。`session.manage` 的 `select(session_id, message_id=...)` 可打开并定位。

## 工具交接

声明 `session.handoff`，在工具执行上下文中调用 `submit(source_session_id=tool_ctx["session_id"], title=title, content=body, text=next_prompt)`。来源必须与当前请求一致。仅在请求正常结束后创建目标并发送继续指令，取消或失败时丢弃。目标 `SessionStart` 钩子核对 `handoff.target_session_id` 后再注入正文，避免全局待领取文件。

## 后台普通会话

工具声明 `session.thread`，从 `tool_ctx["capabilities"]["session.thread"]` 取接口字典。该能力以当前执行会话作为发起方，目标作为普通会话出现在工作区侧栏。

- `create(prompt=..., title=..., isolated_worktree=False)` 提交首条任务，返回 `thread_id` 和 `request_id`。可指定以当前 Git HEAD 新建工作树。
- `status(thread_id)` 返回运行状态和序号。处理审批或提问时的状态为 `needs_attention`。
- `subscribe(thread_id, notify)` 登记无参状态回调，返回可重复调用的退订函数。回调可能在后台线程触发，应只通知等待方；需要状态时由工具调用方重新读取。插件卸载会清理订阅。
- `messages(thread_id)` 返回标题和可见文本消息，插件自行决定分页和展示方式。等待上限和取消策略也由插件控制。

## 验证

同窗口 A 发起任务后切到 B，A 的结果只回 A。两个窗口并发时分开统计。测试会话移除、停止或失败、权限缺失、卸载重载后订阅仅一次。离线用 `assets/offline_testkit` 验证 surface 和声明裁剪，真实生命周期仍需在宿主中验证。
