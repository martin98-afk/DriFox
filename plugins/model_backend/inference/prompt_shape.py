"""协议消息结构只用于定位差异，不参与前缀的内容比较。"""


class History(tuple):
    """保留指纹元组的比较语义，兼容热更新前已存在的快照。"""

    kinds: tuple[str, ...]

    def __new__(cls, hashes, sample):
        history = super().__new__(cls, hashes)
        history.kinds = tuple(map(_kind, sample))
        return history


def _kind(item):
    """差异点只暴露固定结构类别。兼容协议可把工具结果和提示合在同一 user 块。"""
    if not isinstance(item, dict):
        return "other"
    role = item.get("role")
    item_type = item.get("type")
    if item_type == "function_call_output" or role == "tool":
        return "tool_result"
    if item_type == "function_call" or item.get("tool_calls"):
        return "tool_call"
    if item_type == "reasoning":
        return "reasoning"
    content = item.get("content")
    label = role if role in ("assistant", "user", "system", "developer") else "other"
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") in ("tool_result", "tool_use"):
                label = "tool_result" if block["type"] == "tool_result" else "tool_call"
            if role == "user" and isinstance(text := block.get("text"), str) and text.startswith("<internal_context "):
                return "context_tag"
    elif role == "user" and isinstance(content, str) and content.startswith("<internal_context "):
        return "context_tag"
    return label
