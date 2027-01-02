"""桌面存储就绪和退出屏障。进程启停由当前代服务入口绑定。"""


def storage_ready():
    from ..dependencies import prepare_storage

    return prepare_storage()


def flush():
    # This is the exit barrier before the desktop releases its single-instance
    # lock. The execution process still owns the clean-shutdown marker.
    from ..dependencies import finish_storage

    return finish_storage()
