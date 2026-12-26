"""主会话的固定发现规则和有界能力概览。插件元数据仅出现在工具说明。"""

import re
import unicodedata
from collections import Counter

from app.tools.registry import GROUP_DEFAULT_DANGEROUS, GROUP_DEFAULT_SAFE, ToolRegistry

# 固定文本，不插入用户目标、模型名、时间或插件提供的字符串。
DISCOVERY_RULE = (
    "工具列表可能不完整。实际操作缺少合适工具时，先用 tool_search(mode=\"discover\", queries=[任务描述]) "
    "按用途或步骤查找，勿直接断言无能力。优先专用工具，未命中换关键词。"
    "按需工具用 tool_names 查参数，再用 tool_execute 调用。遵守权限，核验实返，避免重复执行。普通问答无需搜索。"
)
OVERVIEW_PREFIX = "按需能力概览"
_LABEL = re.compile(r"[\w.+\-\u00b7 ]{1,32}")


def _label(value):
    """限制为短标签。不将多行说明、指令块、参数或连接地址写进概览。"""
    if not isinstance(value, str) or len(value) > 64:
        return ""
    text = unicodedata.normalize("NFKC", value).strip()
    return text if _LABEL.fullmatch(text) and not text.isdecimal() else ""


def _topic(entry, name, description):
    # 优先保留插件声明的语义分组，缺少分组时使用领域词、显示名、说明首句。
    if entry:
        group = _label(entry.group)
        if group and group not in (GROUP_DEFAULT_SAFE, GROUP_DEFAULT_DANGEROUS):
            return group
        terms = (entry.metadata or {}).get("discovery_terms")
        if isinstance(terms, (list, tuple)):
            for term in terms[:8]:
                if label := _label(term):
                    return label
        if entry.cn_name != name and (label := _label(entry.cn_name)):
            return label
        description = entry.description or description
    if isinstance(description, str):
        phrase = re.split(r"[\n。，,;；:：!?！？(（]", description[:64], 1)[0].strip()
        if label := _label(re.sub(r"\s*\d+\s*", "", phrase)):
            return label
    return _label(re.split(r"[_\-.]", name, 1)[0])


def overview(local, connected, servers):
    """输入仅含本会话授权且延后的工具。不扫描完整注册表，不连接服务。"""
    registry = ToolRegistry.get_instance()
    groups = Counter()
    for fn in local:
        name = fn["name"]
        label = _topic(registry.get(name), name, fn.get("description"))
        if label:
            groups[label] += 1

    def labels(values):
        return sorted({label for v in values if (label := _label(v))})

    # 每类独立限额，避免大插件的一批同类能力挤掉其他服务。
    parts = []
    for prefix, values, limit, budget in (
        ("", sorted(groups, key=lambda g: (-groups[g], g)), 12, 144),
        ("MCP ", labels(connected), 6, 72),
        ("待连接 MCP ", labels(servers), 4, 48),
    ):
        if not values:
            continue
        shown = []
        for item in values:
            if len(item) + 1 <= budget:
                shown.append(item)
                budget -= len(item) + 1
            if len(shown) == limit or budget <= 1:
                break
        if shown:
            parts.append(prefix + "、".join(shown) + ("…" if len(shown) < len(values) else ""))
    if not parts:
        return ""
    return OVERVIEW_PREFIX + "（快照，仅作检索线索）：" + "；".join(parts) + "。实时目录用 mode=list。"
