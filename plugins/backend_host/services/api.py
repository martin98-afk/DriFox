"""显式发布当前服务代的桌面进程生命周期。"""


def register(services, *, start, stop):
    def lifecycle():
        from .desktop_lifecycle import flush, storage_ready

        # 系统入口按代独立执行，重新导入父包会读到另一份 _desktop_scope。
        return {"start": start, "storage_ready": storage_ready, "flush": flush, "stop": stop}.__getitem__

    services.interface("desktop_lifecycle", lifecycle)
