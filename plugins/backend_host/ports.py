"""每个公开端口单独授权。消息只投给本端当前一代处理器。"""

role = ""
channel = None


class Port:
    def __init__(self, name):
        self.name = name
        self.handler = None

    @property
    def side(self):
        return role

    def bind(self, handler):
        self.handler = handler

        def release():
            if self.handler is handler:
                self.handler = None

        return release

    def call(self, operation, *args, **kwargs):
        if channel is None:
            raise ConnectionError("进程尚未连接")
        return channel.call("port", port=self.name, operation_name=operation, args=args, kwargs=kwargs)

    def notify(self, operation, *args):
        if channel is not None and not channel.closed.is_set():
            channel.send(op="port", data=dict(port=self.name, operation_name=operation, args=args))


subagents = Port("subagents")
frontend = Port("frontend")
_ports = {port.name: port for port in (subagents, frontend)}


def deliver(port, operation_name, args, kwargs=None):
    handler = _ports[port].handler
    if handler:
        return handler(operation_name, *args, **(kwargs or {}))
    if kwargs is not None:
        raise LookupError("目标插件没有注册处理器")
