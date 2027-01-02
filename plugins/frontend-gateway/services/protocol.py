"""同一协议支持管道与 HTTP。仅调度公开的三种能力。"""

import json
import threading
from collections import deque
from concurrent.futures import Future

from drifox_zero.sdk import post_to_main


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


class Events:
    """按字节数和事件数限制重放队列。丢失增量时客户端读取同一序号下的完整快照。"""

    def __init__(self, baseline=0):
        self.items = deque()
        self.size = 0
        self.condition = threading.Condition()
        self.closed = False
        self.dropped = self.latest = baseline

    def append(self, event):
        size = len(encode(event))
        with self.condition:
            if self.closed:
                return
            seq = event["seq"]
            if seq <= self.latest:
                return
            if seq != self.latest + 1:
                self.items.clear()
                self.size = 0
                self.dropped = seq - 1
            self.latest = seq
            self.items.append((size, event))
            self.size += size
            while self.size > 2 * 1024 * 1024 or len(self.items) > 1024:
                cost, item = self.items.popleft()
                self.dropped = max(self.dropped, item["seq"])
                self.size -= cost
            self.condition.notify_all()

    def close(self):
        with self.condition:
            self.closed = True
            self.items.clear()
            self.condition.notify_all()

    def advance(self, seq):
        # 快照可能先于在途通知到达。只跳过已覆盖的前缀，不倒退其他读者的游标。
        with self.condition:
            if seq > self.latest:
                self.items.clear()
                self.size = 0
                self.dropped = self.latest = seq
                self.condition.notify_all()

    def read(self, after, wait_ms=0):
        if type(after) is not int or after < 0 or type(wait_ms) is not int or not 0 <= wait_ms <= 25000:
            raise ValueError("无效的事件游标或等待时长")
        with self.condition:
            self.condition.wait_for(
                lambda: self.closed or self.latest != after,
                timeout=wait_ms / 1000,
            )
            if self.closed:
                raise PermissionError
            events = [event for _, event in self.items if event["seq"] > after]
            # 游标大于当前序号表示曾连接过其它进程或已释放的会话。
            gap = not self.dropped <= after <= self.latest
            return {"events": [] if gap else events, "resync": gap}


class Bridge:
    def __init__(self, pool):
        attach = pool["session.library"] if "session.library" in pool else None
        if attach:
            attach()
        self.command = pool["session.command"]
        self.state = pool["session.state"]
        self.subscribe = pool["session.events"]
        self.feeds = {}
        self.closed = False

    def close(self):
        self.closed = True
        for feed, unsubscribe in self.feeds.values():
            feed.close()
            unsubscribe()
        self.feeds.clear()

    def _invoke(self, method, params):
        if self.closed:
            raise PermissionError
        if method == "session.command":
            result = self.command(**params)
            action = params.get("action")
            if action in ("open", "branch", "start"):
                sid = result["session_id"]
                if sid not in self.feeds:
                    feed = Events(result["seq"])
                    self.feeds[sid] = feed, self.subscribe(sid, feed.append)
                    if action == "start":
                        # A first turn may publish before subscription. Force a snapshot if
                        # that prefix already advanced, including a very short completed turn.
                        feed.advance(self.state(sid, query="status")["seq"])
            elif action == "close":
                feed, unsubscribe = self.feeds.pop(params["session_id"])
                feed.close()
                unsubscribe()
            return result
        if method == "session.state":
            result = self.state(**params)
            if params.get("query", "snapshot") == "snapshot" and params.get("session_id") in self.feeds:
                self.feeds[params["session_id"]][0].advance(result["seq"])
            return result
        if method == "session.events":
            if params.keys() - {"session_id", "after", "wait_ms"}:
                raise ValueError("未知事件参数")
            sid = params.get("session_id")
            if sid not in self.feeds:
                raise PermissionError
            return self.feeds[sid][0]
        raise ValueError("未知方法")

    def exchange(self, line):
        """在传输线程等待事件，只将短时会话操作串行送到主线程。"""
        message_id = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not isinstance(request.get("params", {}), dict):
                raise ValueError("请求需要 JSON 对象")
            identifier = request.get("id")
            if type(identifier) not in (int, str) or len(str(identifier)) > 160:
                raise ValueError("请求需要标识")
            message_id = identifier
            method = request.get("method")
            params = request.get("params", {})
            future = Future()

            def run():
                if not future.set_running_or_notify_cancel():
                    return
                try:
                    future.set_result(self._invoke(method, params))
                except Exception as exc:
                    future.set_exception(exc)

            if not post_to_main(run):
                raise RuntimeError
            try:
                result = future.result(timeout=30)
            except TimeoutError:
                future.cancel()
                raise
            if method == "session.events":
                result = result.read(params.get("after", 0), params.get("wait_ms", 0))
            return encode({"id": message_id, "result": result})
        except PermissionError:
            code = "session_unavailable"
        except BlockingIOError:
            code = "session_busy"
        except (ValueError, KeyError, TypeError, RecursionError):
            code = "invalid_request"
        except TimeoutError:
            code = "timeout"
        except Exception:
            code = "operation_failed"
        return encode({"id": message_id, "error": {"code": code}})
