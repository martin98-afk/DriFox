def execution_groups(items, *, streaming):
    """当前输出留在组外，过程定型后与相邻的已完成步骤合并。"""
    start = None
    for index, item in enumerate(items):
        activity = item.phase == "process" or item.kind in ("reasoning", "tool", "blank")
        live = streaming and (item.state == "running" or (item.kind == "reasoning" and index == len(items) - 1))
        if activity and not live:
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
