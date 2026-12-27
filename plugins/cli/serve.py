"""无窗口的应用入口。消息循环由基础服务驱动，传输由可选前端插件提供。"""

import json
import os
import signal
import sys
import threading
from contextlib import ExitStack, redirect_stdout

from .dependencies import dispatch, plugin_host


def run(args):
    from drifox_zero.sdk import pool_for
    from loguru import logger

    logger.add(sys.stderr, level="WARNING", diagnose=False)
    # 在加载用户插件、启动工具子进程前取走服务令牌，避免被自动继承。
    token = os.environ.pop("DRIFOX_FRONTEND_TOKEN", "")
    stopped = threading.Event()
    with ExitStack() as stack:
        output = sys.stdout
        stack.enter_context(redirect_stdout(sys.stderr))
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(sig, lambda *_: stopped.set())
            stack.callback(signal.signal, sig, previous)
        host = plugin_host()
        stack.callback(host.stop)
        host.start_runtime()
        ready = {"type": "ready", "version": 1}
        if args.port is not None or args.stdio:
            pool = pool_for(plugin="cli", surface="ui")
            name = "service.frontend-gateway:serve"
            if pool is None or name not in pool:
                raise RuntimeError("未找到可用的前端网关服务")
            bridge = pool[name](port=args.port, stdio=args.stdio, output=output, stopped=stopped, token=token)
            stack.callback(bridge["close"])
            ready.update(bridge["address"])
        print(json.dumps(ready), file=output, flush=True)
        dispatch.wait_for(stopped.is_set)
