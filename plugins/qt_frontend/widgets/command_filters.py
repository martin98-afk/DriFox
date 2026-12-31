"""输入框和斜杠候选共用的分类名称、补全和过滤语法。"""

# 前缀、中文别名、实际过滤类型、图标、说明。按菜单展示顺序排列。
_CATEGORIES = (
    ("skill", "技能", "skill", "技能", "搜索已安装的技能"),
    ("agent", "智能体", "agent", "智能体", "搜索可调用的智能体"),
    ("prompt", "提示词", "prompt", "message-square-text", "搜索提示词模板"),
    ("ui", "插件", "ui", "plug", "搜索插件提供的界面入口"),
    ("cmd", "命令", "command", "shell", "搜索功能命令"),
)
_TYPES = {alias: kind for key, label, kind, _, _ in _CATEGORIES for alias in (key, label)}


def category_suggestions(query: str) -> list[dict[str, str]]:
    """只补全首个未写完的 # 分类。完整分类直接进入原有筛选。"""
    if not query.startswith("#") or query[1:] in _TYPES:
        return []
    prefix = query[1:]
    return [
        {
            "type": "category",
            "name": "#" + key,
            "completion": "#" + (key if key.startswith(prefix) else label),
            "label": label,
            "icon": icon,
            "description": desc,
        }
        for key, label, _, icon, desc in _CATEGORIES
        if key.startswith(prefix) or label.startswith(prefix)
    ]


def parse_type_filter(query: str) -> tuple[set[str] | None, str]:
    """识别 #skill、#技能、type:skill|type:ui，保留其余文本供原有搜索使用。"""
    kinds = set()
    words = []
    for token in query.split():
        if token.startswith("type:"):
            for part in token[5:].split("|"):
                kind = _TYPES.get(part.removeprefix("type:"))
                if kind:
                    kinds.add(kind)
        elif token.startswith("#"):
            # 兼容 #agent|search 和 #agent&search，不把未知标签吞掉。
            parts = [part for part in token[1:].replace("&", "|").split("|") if part]
            if parts and parts[0] in _TYPES:
                kinds.add(_TYPES[parts[0]])
                words.extend(parts[1:])
            else:
                words.append(token)
        else:
            words.append(token)
    return kinds or None, " ".join(words)
