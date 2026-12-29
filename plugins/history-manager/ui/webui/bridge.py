# -*- coding: utf-8 -*-
"""JS ↔ Python 桥接：Promise RPC + 事件推送 + 帧内合并。

只依赖 PyQt5 与 `drifox_zero.sdk`，不碰主程序内部模块。

三件事：

1. **Promise RPC** —— JS 侧 `drifox.rpc('list', {kw}).then(...)`，有返回值、有
   错误、可异步。异常统一转成 `{ok: false}`，Promise 不会悬空。
2. **事件推送** —— Python 侧 `page.emit('data', payload)`。
3. **帧内合并** —— 同一事件循环轮次内的多条事件合成**一次** `runJavaScript`。
   高频推送逐条下发会把帧队列打爆，合并后每轮最多一次。

事件按名字去重、保留最后一份 payload。所以事件名用**固定词表**，不要拼
`item:123` 这类动态名 —— 动态数据合并成一个列表 payload 批量给。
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
        self._queue: dict[str, Any] = {}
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
        """推一条事件；同轮次内同名事件只保留最后一份。

        state（增量补丁）例外：按子字典（rows/members/unreadRows/…）合并，
        同轮多条 patch 不会互相覆盖丢更新。
        """
        # 同一拍的切换只取最后一次选中，但先到的不同会话标题、时间也要保留。
        if event == "data":
            self._queue.pop("delta", None)
        elif event == "delta":
            previous = self._queue.get("delta", {})
            if previous.get("edits") or previous.get("fronts"):
                payload = dict(payload)
                merged = dict(previous.get("edits", {}))
                for change in payload.get("fronts", ()):
                    # 新插入的是完整行，旧标题补丁不能盖回去。
                    merged.pop(change["row"]["id"], None)
                    merged.pop(change["drop"], None)
                for sid, fields in payload.get("edits", {}).items():
                    merged[sid] = {**merged.get(sid, {}), **fields}
                if merged:
                    payload["edits"] = merged
                if previous.get("fronts"):
                    payload["fronts"] = previous["fronts"] + payload.get("fronts", [])
                if "base" in previous:
                    payload["base"] = previous["base"]
        if event == "state" and isinstance(payload, dict):
            prev = self._queue.get("state")
            if isinstance(prev, dict):
                merged: dict[str, Any] = {**prev}
                for key, value in payload.items():
                    if isinstance(value, dict) and isinstance(prev.get(key), dict):
                        merged[key] = {**prev[key], **value}
                    else:
                        merged[key] = value
                payload = merged
        self._queue[event] = payload
        if self._ready:
            self._flush.start()

    def discard(self, event: str) -> None:
        """丢弃尚未下发的排队事件（调用方已用更新数据直接同步过 JS）"""
        self._queue.pop(event, None)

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
        batch = [[name, self._queue[name]] for name in self._queue]
        self._queue.clear()
        payload = json.dumps(batch, ensure_ascii=False, default=str)
        # 直接内联 JS 对象字面量时 Servo 解析 200KB 级 payload 要 ~75ms（大列表每次
        # 刷新都卡在这里）；字符串字面量 + JSON.parse 只要 ~12ms。json.dumps 默认
        # ensure_ascii=True 把字符串转成全 ASCII 字面量，避免行分隔符等转义坑。
        self._page.run_js(
            "window.__drifoxEvents && window.__drifoxEvents(JSON.parse("
            + json.dumps(payload) + "))"
        )
