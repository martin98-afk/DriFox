"""JSON window actions for desktop(). Keep native Qt objects in the UI pool."""


def _text(value):
    return value if type(value) is str else ""


def invoke(link, cap, method, params):
    target = link._ready[cap]
    if cap == "window.workbench":
        fields = {
            "open": {"key"},
            "refresh": set(),
            "collapse_if_auto": set(),
            "close_tab": {"tab_id"},
            "update_tab": {"tab_id", "title"},
        }
        if params.keys() != fields.get(method) or any(type(v) is not str for v in params.values()):
            raise ValueError("工作台参数无效")
        if any(not params[k].strip() for k in ("key", "tab_id") if k in params):
            raise ValueError("工作台标识不能为空")
        api = target() if callable(target) else target
        if method in ("open", "refresh"):
            return api[method](**params, receipt=True) is True
        return api[method](**params) is True

    if params:
        raise ValueError("此窗口操作不接受参数")
    if cap == "window.events":
        if link._window_poll is None:
            link._window_poll, release = target(watch=True)
            link._subscriptions.add(release)
        revision, index = link._window_poll()
        if type(revision) is not int or (index is not None and type(index) is not int):
            raise ValueError("窗口事件格式无效")
        return {"revision": revision, "index": index}
    if cap == "window.focus_main":
        return target() is True
    if cap == "window.list":
        return sorted({_text(wid) for wid in target()} - {""})
    row = target(view=True)
    if not isinstance(row, dict):
        return None
    keys = ("window_id",) if cap == "window.active" else ("window_id", "session_id", "project", "workdir")
    return {key: _text(row.get(key)) for key in keys}
