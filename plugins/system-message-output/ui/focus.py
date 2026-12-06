def execution_groups(items, *, streaming):
    """整条回复结束后收起相邻的过程步骤。"""
    start = None
    for index, item in enumerate(items):
        activity = item.phase == "process" or item.kind in ("reasoning", "tool", "blank")
        if activity:
            if start is None:
                start = index
        elif start is not None:
            yield start, index, False
            start = None
    if start is not None:
        yield start, len(items), False


def execution_label(items):
    tools = sum(item.kind == "tool" for item in items)
    return f"执行过程 · {tools} 次工具调用" if tools else "执行过程"
