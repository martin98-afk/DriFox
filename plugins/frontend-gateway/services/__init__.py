"""只有调用服务入口才创建传输通道，加载插件本身不启动监听。"""


def register_services(pool):
    def publish(ready):
        def serve(**options):
            from .transport import start

            bridge = start(ready, **options)
            ready.on_dispose(bridge["close"])
            return bridge

        ready.provide("service.frontend-gateway:serve", serve)

    pool.inject(["session.command", "session.state", "session.events"], publish, optional=["session.library"])
