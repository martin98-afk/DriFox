"""主线程通知入口。当前前端负责将主线程任务交给自己的事件循环。"""

from ..infra.dispatch import is_owner_thread, post


def install_guard() -> None:
    """旧 SDK 的初始化入口。主线程队列现在由启动入口装配。"""


def post_to_main(fn) -> bool:
    if is_owner_thread():
        fn()
        return True
    return post(fn)
