"""执行环境按客户端作用域登记。前端可以操作工作目录和文件记录，取不到执行器。"""

import weakref

_executors = weakref.WeakValueDictionary()


def attach(scope_id, executor):
    if not scope_id:
        return None
    _executors[scope_id] = executor
    reference = weakref.ref(executor)

    def release():
        if _executors.get(scope_id) is reference():
            _executors.pop(scope_id, None)

    return release


def executor_for(scope_id):
    return _executors.get(scope_id)


def invoke(scope_id, action, *args, **kwargs):
    executor = executor_for(scope_id)
    if executor is None:
        raise LookupError("执行环境不可用")
    if action in ("set_current_project", "get_workdir", "set_workdir"):
        return getattr(executor, action)(*args, **kwargs)
    if action in (
        "clear_session", "get_operations_for_preview", "get_operations_for_calls",
        "get_all_operations_for_session", "is_tracked_operation", "rollback_operations",
    ):
        return getattr(executor.file_recorder, action)(*args, **kwargs)
    raise ValueError("未知工作目录操作")
