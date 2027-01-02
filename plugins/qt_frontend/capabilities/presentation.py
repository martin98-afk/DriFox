"""桌面展示协议。输入和输出仅为数据，调度回调只在宿主内构造。"""

NOTICES = ("ui.notify", "ui.tray.notify")
ACTIONS = (*NOTICES, "theme.read", "ui.icons", "ui.post")
KINDS = ("success", "info", "warning", "error")


def _notice(channel, params):
    fields = {"title", "message"}
    if channel == "ui.notify":
        fields.update(("kind", "duration"))
    if type(params) is not dict or params.keys() - fields:
        raise ValueError("通知参数无效")
    if any(type(params.get(key)) is not str for key in ("title", "message")):
        raise ValueError("通知标题和正文必须是字符串")
    kind = params.get("kind", "success")
    duration = params.get("duration", 5000)
    if type(kind) is not str or kind not in KINDS:
        raise ValueError("通知类型无效")
    if type(duration) is not int or not -1 <= duration <= 2_147_483_647:
        raise ValueError("通知时长无效")
    return dict(params)


def _theme(snapshot):
    result = {}
    for key, expected in (
        ("theme_id", str),
        ("theme_name", str),
        ("is_dark", bool),
        ("font_family", str),
        ("font_size", int),
    ):
        if type(snapshot.get(key)) is expected:
            result[key] = snapshot[key]
    colors = snapshot.get("colors")
    if isinstance(colors, dict):
        result["colors"] = {k: v for k, v in colors.items() if type(k) is str and type(v) is str}
    return result


def invoke(ready, enabled, live, action, params):
    if action not in ACTIONS or action not in enabled:
        raise PermissionError("未开放展示操作")
    if action in NOTICES:
        ready[action](**_notice(action, params))
        return None
    if action == "ui.post":
        channel = params.get("channel")
        if type(channel) is not str or channel not in NOTICES or channel not in enabled:
            raise PermissionError("需要对应的通知能力")
        if params.keys() != {"channel", "notice"}:
            raise ValueError("只能投递通知")
        notice = _notice(channel, params["notice"])

        target = ready[channel]

        def deliver():
            try:
                live()
            except RuntimeError:
                return
            try:
                target(**notice)
            except PermissionError:
                # 排队过程中目标能力可能单独被撤销。
                return

        ready[action](deliver)
        return None
    if params:
        raise ValueError("读取展示信息不接受参数")
    if action == "theme.read":
        return _theme(ready[action]())
    # 使用语义名，保留别名，不传输枚举、资源路径或渲染对象。
    return sorted(name for name in ready[action].__members__ if type(name) is str and name.isupper())
