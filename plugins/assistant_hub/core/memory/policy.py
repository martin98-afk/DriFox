"""长期记忆的生效范围、冲突隔离、关系检索。快照和按轮检索共用。"""

import re
import unicodedata
from collections import defaultdict, deque
from datetime import date

_ASSIGN = re.compile(r"^\s*([\w.-]{2,64})\s*(?:=|：|:)\s*([\w./-]{1,96})[。.]?\s*$")


def fold(text):
    return unicodedata.normalize("NFKC", text).strip().casefold()


def claim(row, node):
    if node.get("subject"):
        return fold(node["subject"]), node["value"]
    match = _ASSIGN.fullmatch(row.text)
    return (fold(match[1]), match[2]) if match else ("", "")


def verdicts(rows, bindings, version="", today=None):
    """版本限定必须显式命中。相同属性的项目值覆盖全局值，同级不同取值一并隔离。"""
    today = today or date.today().isoformat()
    groups = defaultdict(list)
    blocked = {}
    for row in rows:
        node = bindings.get(row.key, {})
        if node.get("valid_from", "") > today:
            blocked[row.key] = "尚未生效"
        elif node.get("valid_until", "9999-12-31") < today:
            blocked[row.key] = "已过期"
        elif node.get("version") and fold(node["version"]) != fold(version):
            blocked[row.key] = "仅限版本 " + node["version"]
        else:
            subject, value = claim(row, node)
            if subject:
                groups[subject].append((row, fold(value), bool(node.get("version"))))
    for subject, group in groups.items():
        priority = max((r.scope == "project", specific) for r, _, specific in group)
        winners = set()
        for row, value, specific in group:
            if (row.scope == "project", specific) != priority:
                blocked[row.key] = "更具体的约定优先"
            else:
                winners.add(value)
        if len(winners) > 1:
            for row, _, _ in group:
                if row.key not in blocked:
                    blocked[row.key] = "冲突待核对 " + subject
    return blocked


def expand(ranked, facts, bindings, blocked, steps):
    """沿显式有向边向外走至多三跳。实体名称仅在当前层解析，环和失效节点截断。"""
    index = {(r.scope, bindings[r.key]["name"]): r for r in facts if r.key in bindings and r.key not in blocked}
    seen = set()
    for score, start in sorted(ranked, key=lambda x: -x[0])[:4]:
        if start.key in blocked:
            continue
        queue = deque([(start, [])])
        while queue and len(seen) < 32:
            row, path = queue.popleft()
            if row.key in seen:
                continue
            seen.add(row.key)
            if path:
                yield max(1, score - 2 * len(path)), row, start.ref + " → " + " → ".join(path)
            if len(path) >= 3:
                continue
            node = bindings.get(row.key, {})
            for step, label in steps.items():
                if target := index.get((row.scope, node.get(step))):
                    queue.append((target, [*path, label]))


def filtered(state, text, rows, blocked):
    if not blocked:
        return state, text
    hidden = {r.ref for r in rows if r.key in blocked}
    state = dict(state, entries={k: v for k, v in state["entries"].items() if k not in hidden})
    text = "\n".join("" if f"L{n}" in hidden else line for n, line in enumerate(text.splitlines(), 1))
    return state, text


def version_from(query, bindings):
    versions = {n["version"] for n in bindings.values() if n.get("version")}
    hits = {v for v in versions if re.search(r"(?<![\w.-])" + re.escape(v) + r"(?![\w.-])", query, re.I | re.ASCII)}
    return hits.pop() if len(hits) == 1 else ""
