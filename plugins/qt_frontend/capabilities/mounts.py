"""宿主内部的挂载事务。与控件类型、事件循环和插件可调用的操作无关。"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

Cleanup = Callable[[], None]


@contextmanager
def mount(scope, dispatch: Callable[[Cleanup], None], detach: Cleanup) -> Iterator[Cleanup]:
    """先登记回收，再允许构造。构造中重入卸载时等调用方记录完部分成果再回滚。

    mount 与 detach 在宿主线程串行执行。作用域允许从其他线程关闭，由适配器调度。
    返回的 unmount 使用同一个一次性清理句柄，不向插件暴露资源或清理回调。
    """
    building = True
    requested = False

    def dispose():
        nonlocal requested
        if building:
            requested = True
        else:
            detach()

    unmount = scope.on_dispose(lambda: dispatch(dispose))
    try:
        yield unmount
        if requested or scope.closed:
            raise RuntimeError("注册期间插件已卸载")
    except BaseException:
        # 即使另一线程已取走清理句柄，排队中的 dispose 也只能标记失败。
        unmount()
        detach()
        raise
    else:
        building = False


def owns_entry(ctx, entry) -> bool:
    """只根据宿主登记的归属判断，不采信请求中的插件名。"""
    if ctx.scope is not None and ctx.scope.closed:
        return False
    return bool(ctx.plugin and entry is not None and entry.plugin_name == ctx.plugin)
