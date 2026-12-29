"""子进程管道与显式启用的本地 HTTP 端点。传输层不访问模型配置或会话对象。"""

import io
import os
import secrets
import sys
import threading
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast

from .protocol import Bridge

_LIMIT = 1024 * 1024


def _stdio(bridge, output, stopped):
    try:
        # 独立文件描述符避免进程停止时读线程占用解释器的标准输入锁。
        with io.open(os.dup(sys.stdin.fileno()), "rb") as source:
            while not stopped.is_set():
                line = source.readline(_LIMIT + 1)
                if not line or len(line) > _LIMIT:
                    break
                result = bridge.exchange(line)
                output.buffer.write(result + b"\n")
                output.buffer.flush()
    finally:
        stopped.set()


class _LocalServer(ThreadingHTTPServer):
    def __init__(self, port, bridge, token):
        self.bridge = bridge
        self.authorization = b"Bearer " + token
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(("127.0.0.1", port), _Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class _Handler(BaseHTTPRequestHandler):
    timeout = 10

    def handle(self):
        # 浏览器刷新或断网会提前关闭长轮询连接；退出请求线程并归还并发槽。
        # 这不是会话执行失败，不能把正常断连当成服务端错误输出堆栈。
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def log_message(self, format, *args):
        # 不把消息、凭据或请求路径输出到日志。
        pass

    def do_POST(self):
        server = cast(_LocalServer, self.server)
        if self.path != "/v1" or "Origin" in self.headers:
            self.send_error(403)
            return
        if not secrets.compare_digest(self.headers.get("Authorization", "").encode("latin-1"), server.authorization):
            self.send_error(401)
            return
        if self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers:
            self.send_error(415)
            return
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            size = -1
        if not 0 < size <= _LIMIT:
            self.send_error(413)
            return
        request = self.rfile.read(size)
        if len(request) != size:
            self.send_error(400)
            return
        data = server.bridge.exchange(request)
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def open_transport(pool, *, port, stdio, output, stopped, token=""):
    with ExitStack() as stack:
        bridge = Bridge(pool)
        stack.callback(stopped.set)
        stack.callback(bridge.close)
        if stdio:
            address = {"transport": "stdio"}
            thread = threading.Thread(target=_stdio, args=(bridge, output, stopped), daemon=True)
            thread.start()
        else:
            if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
                raise ValueError("请通过 DRIFOX_FRONTEND_TOKEN 设置至少 32 位的随机令牌")
            server = _LocalServer(port, bridge, token.encode("ascii"))
            stack.callback(server.server_close)
            thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
            thread.start()
            stack.callback(thread.join, 2)
            stack.callback(server.shutdown)
            address = {"transport": "http", "url": f"http://127.0.0.1:{server.server_port}/v1"}
        yield {"address": address, "close": stack.close}
