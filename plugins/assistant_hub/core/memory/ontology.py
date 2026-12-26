"""可选的轻量本体。长期条目描述实体，项目条目可以引用支持证据或取代旧诊断。"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from functools import lru_cache

KINDS = {"component": "组件", "tool": "工具", "decision": "决策", "constraint": "约束", "preference": "偏好"}
RELATIONS = {"evidence": "依据", "supersedes": "取代"}


def _fold(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _names(concept):
    return [concept["name"], *concept["aliases"]]


def _identity(row):
    # 项目行号只用于定位。插入前文、整体换行时，标题和正文不变则绑定仍有效。
    return row.binding_key.hex()


def _valid_edges(data):
    return (
        isinstance(data, dict)
        and len(data) <= 8
        and all(
            isinstance(value, str)
            and re.fullmatch(r"[a-f0-9]{24}", value)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}#[1-9]\d{0,7}", ref)
            for ref, value in data.items()
        )
    )


def _path(manager, aid, wd, scope):
    if scope == "project" and not wd:
        raise ValueError("未选择项目，无法操作项目本体")
    folder = manager.assistant_dir(aid) if scope == "global" else manager._core_store().project_dir(wd, aid)
    return folder / "ontology.json"


@lru_cache(maxsize=32)
def _load(path, version):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("bindings"), dict):
        raise ValueError("无法识别的本体版本，请检查 ontology.json")
    return raw["bindings"]


def _validate(data, scope):
    if not isinstance(data, dict) or data.get("kind") not in KINDS:
        raise ValueError("concept.kind 需要 component/tool/decision/constraint/preference")
    aliases = data.get("aliases", [])
    if not isinstance(aliases, list) or len(aliases) > 8:
        raise ValueError("aliases 需要数组，最多 8 个明确别名")
    names = [data.get("name"), *aliases]
    if any(not isinstance(n, str) or not re.fullmatch(r"[^\r\n<>]{2,64}", n.strip()) for n in names):
        raise ValueError("实体名和别名各 2 至 64 字，不能包含换行和标签")
    names = [n.strip() for n in names]
    if len(set(map(_fold, names))) != len(names):
        raise ValueError("实体名和别名不可重复")
    if scope == "global" and any(data.get(k) for k in RELATIONS):
        raise ValueError("全局实体不得引用项目执行日志")
    return {"name": names[0], "kind": data["kind"], "aliases": names[1:]}


def _links(manager, aid, wd, data):
    """记录日期、序号与内容指纹，归档改名不改变证据身份。"""
    recall = manager._core_recall()
    links = {}
    seen = set()
    for relation in RELATIONS:
        refs = data.get(relation, [])
        if not isinstance(refs, list) or len(refs) > 8:
            raise ValueError(f"{relation} 需要数组，每类最多 8 条")
        links[relation] = {}
        for ref in refs:
            if not isinstance(ref, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}#[1-9]\d{0,7}", ref):
                raise ValueError("日志引用格式为 YYYY-MM-DD#当日序号，从 1 起")
            if ref in seen:
                raise ValueError("同一日志不能重复引用或同时作为依据和被取代项")
            seen.add(ref)
            row = recall.log_by_ref(manager._core_store(), wd, aid, ref)
            if row is None:
                raise ValueError(f"找不到执行日志 {ref}")
            links[relation][ref] = row.key.hex()
    return links


def bind(manager, aid, wd, scope, ref, base, data):
    """调用方持有助手事务锁。绑定和解绑均要求当前正文版本。"""
    path = _path(manager, aid, wd, scope)
    recall = manager._core_recall()
    if scope == "global":
        rows = list(recall.global_records(manager.memory_state(aid)))
        current = manager.memory_fingerprint(aid, scope)
    else:
        text, current = manager.read_versioned_project(aid, wd)
        rows = list(recall.project_records(text))
    if not base or base != current:
        raise ValueError(f"需要当前版本 base，先 memory_read(scope={scope})")
    target = next((r for r in rows if r.ref == ref), None)
    if not target:
        raise ValueError("请指定生效的全局 id 或项目行号 L数字，可用 scope=recall 查询")
    store = manager._core_store()
    old = _load(path, store.memory_fingerprint(path))
    # 只有源条目仍在且内容一致的关系能够参与检索。下次编辑时清理失效的绑定。
    live = {_identity(r) for r in rows}
    bindings = {k: v for k, v in old.items() if k in live}
    key = _identity(target)
    if sum(_identity(r) == key for r in rows) > 1:
        raise ValueError("同标题出现重复原文，需先去重再绑定")
    if data is None:
        if key not in bindings:
            raise ValueError("该条目没有生效的本体绑定")
        del bindings[key]
    else:
        concept = _validate(data, scope)
        concept.update(_links(manager, aid, wd, data))
        names = set(map(_fold, _names(concept)))
        for k, other in bindings.items():
            if k == key:
                continue
            if names.intersection(map(_fold, _names(other))):
                raise ValueError("该范围已有同名实体或别名，不能自动合并")
            if set(concept["supersedes"]).intersection(other["supersedes"]):
                raise ValueError("同一历史诊断已被另一条记忆取代，请先核对现有绑定")
        bindings[key] = concept
    body = json.dumps({"version": 1, "bindings": bindings}, ensure_ascii=False, indent=2)
    store._atomic_write(path, body + "\n")
    return f"{scope} {ref} 已" + ("更新本体绑定" if data is not None else "解除本体绑定")


def resolve(manager, aid, wd, rows, *, strict=False):
    """按物理作用域加载，损坏的可选索引不应阻断普通文本召回。"""
    live = {}
    for scope in ("global", "project") if wd else ("global",):
        path = _path(manager, aid, wd, scope)
        try:
            bindings = _load(path, manager._core_store().memory_fingerprint(path))
            if not bindings:
                continue
            counts = Counter(_identity(r) for r in rows if r.scope == scope)
            for row in rows:
                if row.scope != scope or not (data := bindings.get(_identity(row))):
                    continue
                if counts[_identity(row)] != 1:
                    continue
                concept = _validate(data, scope)
                for rel in RELATIONS:
                    if not _valid_edges(data.get(rel)):
                        raise ValueError("本体关系格式错误")
                    concept[rel] = data[rel]
                live[row.key] = concept
        except OSError, ValueError, TypeError, KeyError:
            if strict:
                raise
    return live


def matches(needle, concept):
    for name in _names(concept):
        word = _fold(name)
        if word.isascii():
            if re.search(r"(?<![a-z0-9_])" + re.escape(word) + r"(?![a-z0-9_])", needle):
                return True
        elif word in needle:
            return True
    return False


def describe(manager, aid, wd):
    recall = manager._core_recall()
    rows = list(recall.global_records(manager.memory_state(aid)))
    if wd:
        rows.extend(recall.project_records(manager.read_project_memory(aid, wd).strip()))
    live = resolve(manager, aid, wd, rows, strict=True)
    lines = []
    for row in rows:
        if not (concept := live.get(row.key)):
            continue
        parts = [f"[{row.scope} {row.ref}] {KINDS[concept['kind']]} " + " / ".join(_names(concept))]
        for relation, label in RELATIONS.items():
            for ref, token in concept[relation].items():
                log = recall.log_by_ref(manager._core_store(), wd, aid, ref)
                state = "" if log and log.key.hex() == token else "（原文已变，关系失效）"
                parts.append(f"{label} {ref}{state}")
        lines.append(" · ".join(parts))
    return "\n".join(lines) or "暂无生效的本体绑定。"
