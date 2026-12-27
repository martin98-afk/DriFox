"""主线程通知入口。当前前端负责将主线程任务交给自己的事件循环。"""

from ..infra.dispatch import is_owner_thread, post


def post_to_main(fn) -> bool:
    if is_owner_thread():
        fn()
        return True
    return post(fn)
