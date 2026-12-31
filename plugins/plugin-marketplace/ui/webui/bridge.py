# -*- coding: utf-8 -*-
"""JS ↔ Python 桥接：Promise RPC + 事件推送 + 帧内合并。

只依赖 PyQt5 与 `drifox_zero.sdk`，不碰主程序内部模块。

三件事：

1. **Promise RPC** —— JS 侧 `drifox.rpc('list', {kw}).then(...)`，有返回值、有
   错误、可异步。异常统一转成 `{ok: false}`，Promise 不会悬空。
2. **事件推送** —— Python 侧 `page.emit('data', payload)`。
3. **帧内合并** —— 同一事件循环轮次内的多条事件合成**一次** `runJavaScript`。
   高频推送逐条下发会把帧队列打爆，合并后每轮最多一次。

全局事件按事件名合并。进度、详情和安装审查按插件分别合并，避免并发任务覆盖彼此。
"""

from __future__ import annotations

import json
from typing import Any

from PyQt5.QtCore import QObject, QTimer, pyqtSlot
from loguru import logger

CHANNEL_OBJECT = "webui"

class WebUIBridge(QObject):
    """JS ↔ Python 通道。方法名与 `kit_js` 里的 `drifox` 对应。"""

    def __init__(self, page):
        super().__init__(page)
        self._page = page
        self._queue: dict[tuple[str, str], Any] = {}
        self._ready = False
        self._flush = QTimer(self)
        self._flush.setSingleShot(True)
        self._flush.setInterval(0)
        self._flush.timeout.connect(self._flush_events)

    # ── JS → Python ───────────────────────────────────────

    @pyqtSlot(str, str, result=str)
    def call(self, method: str, args: str) -> str:
        """RPC 入口：返回 ``{"ok": true, "value": …}`` 或 ``{"ok": false, "error": …}``"""
        try:
            payload = json.loads(args) if args else {}
            if not isinstance(payload, dict):
                raise TypeError("RPC 参数必须是对象")
            value = self._page.rpc(method, payload)
            return json.dumps({"ok": True, "value": value}, ensure_ascii=False, default=str)
        except Exception as e:  # noqa: BLE001 - 任何失败都要回到 JS，否则 Promise 悬空
            logger.warning(f"[WebUI] RPC {method} 失败: {e}")
            return json.dumps({"ok": False, "error": str(e) or type(e).__name__}, ensure_ascii=False)

    @pyqtSlot()
    def ready(self) -> None:
        """页面完成握手：先让页面推初始状态，再放行排队事件"""
        self._ready = True
        self._page.on_ready()
        self._flush.start()

    # ── Python → JS ───────────────────────────────────────

    def emit(self, event: str, payload: Any = None) -> None:
        """按最后一次更新顺序发送，防止旧快照覆盖最新进度。"""
        scoped = event in ("progress", "detail", "install_review") and isinstance(payload, dict)
        key = event, payload.get("name", "") if scoped else ""
        self._queue.pop(key, None)
        self._queue[key] = payload
        if self._ready:
            self._flush.start()

    def reset(self) -> None:
        """view 重建后调用：握手状态作废，排队事件等新页面 ready 再发"""
        self._ready = False
        self._flush.stop()

    def _flush_events(self) -> None:
        if not self._ready or not self._queue:
            return
        if self._page.view is None:
            # 页面已挂起：留着，等 resume 后 ready 再发，丢了用户就看不到最新状态
            return
        batch = [[event, value] for (event, _), value in self._queue.items()]
        self._queue.clear()
        payload = json.dumps(batch, ensure_ascii=False, default=str)
        self._page.run_js(f"window.__drifoxEvents && window.__drifoxEvents({payload})")
