"""可选的轻量本体。长期条目描述实体，项目条目可以引用支持证据或取代旧诊断。"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from datetime import date
from functools import lru_cache

KINDS = {"component": "组件", "tool": "工具", "decision": "决策", "constraint": "约束", "preference": "偏好"}
STEPS = {"cause": "原因", "fix": "修复", "verify": "验证"}
FIELDS = {"valid_from", "valid_until", "version", "subject", "value", *STEPS}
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
    if data.keys() - {"name", "kind", "aliases", *RELATIONS, *FIELDS}:
        raise ValueError("未知的实体字段，请检查本体定义")
    aliases = data.get("aliases", [])
    if not isinstance(aliases, list) or len(aliases) > 8:
        raise ValueError("aliases 需要数组，最多 8 个明确别名")
    names = [data.get("name"), *aliases]
    if any(not isinstance(n, str) or not re.fullmatch(r"[^\r\n<>]{2,64}", n.strip()) for n in names):
        raise ValueError("实体名和别名各 2 至 64 字，不能包含换行和标签")
    names = [n.strip() for n in names]
    names = [names[0], *(alias for alias in names[1:] if _fold(alias) != _fold(names[0]))]
    if len(set(map(_fold, names))) != len(names):
        raise ValueError("实体名和别名不可重复")
    if scope == "global" and any(data.get(k) for k in RELATIONS):
        raise ValueError("全局实体不得引用项目执行日志")
    concept = {"name": names[0], "kind": data["kind"], "aliases": names[1:]}
    for key in FIELDS:
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, str) or not re.fullmatch(r"[^\r\n<>]{1,96}", value.strip()):
            raise ValueError(f"{key} 需要 1 至 96 个字符的非空文本")
        value = value.strip()
        if key.startswith("valid_") and date.fromisoformat(value).isoformat() != value:
            raise ValueError("日期格式为 YYYY-MM-DD")
        concept[key] = value
    if concept.get("valid_from", "") > concept.get("valid_until", "9999-12-31"):
        raise ValueError("开始日期不能晚于截止日期")
    if ("subject" in concept) != ("value" in concept):
        raise ValueError("subject 和 value 必须成对提供")
    return concept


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
            if isinstance(ref, str):
                ref = re.sub(r"\s*#\s*", "#", ref.strip().removeprefix("daily ").strip())
            if not isinstance(ref, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}#[1-9]\d{0,7}", ref):
                raise ValueError(f'{relation} 仅填日志标识数组，例如 ["2025-03-01#1"]，去掉摘要、页码和其它字段')
            if ref in seen:
                raise ValueError("同一日志不能重复引用或同时作为依据和被取代项")
            seen.add(ref)
            row = recall.log_by_ref(manager._core_store(), wd, aid, ref)
            if row is None:
                raise ValueError(f"找不到执行日志 {ref}")
            links[relation][ref] = row.key.hex()
    return links


def revision(manager, aid, wd, scope):
    return manager._core_store().memory_fingerprint(_path(manager, aid, wd, scope))


def bind(manager, aid, wd, scope, ref, base, data, *, expected="", pending=None):
    """调用方持有助手事务锁。绑定和解绑均要求当前正文版本。"""
    path = _path(manager, aid, wd, scope)
    recall = manager._core_recall()
    if scope == "global":
        rows = list(recall.global_records(manager.memory_state(aid)))
        current = manager.memory_fingerprint(aid, scope)
    elif pending is not None:
        text, current = pending
        rows = list(recall.project_records(text.strip()))
    else:
        text, current = manager.read_versioned_project(aid, wd)
        rows = list(recall.project_records(text))
    if not base or base != current:
        raise ValueError(f"需要当前版本 base，先 memory_read(scope={scope})")
    target = next((r for r in rows if r.ref == ref), None)
    if not target:
        raise ValueError("请指定生效的全局 id 或项目行号 L数字，可用 scope=recall 查询")
    store = manager._core_store()
    stamp = store.memory_fingerprint(path)
    if expected and stamp != expected:
        raise ValueError("本体已更新，请刷新后再修改")
    old = _load(path, stamp)
    # 只有源条目仍在且内容一致的关系能够参与检索。下次编辑时清理失效的绑定。
    live = {_identity(r) for r in rows}
    bindings = {k: v for k, v in old.items() if k in live}
    key = _identity(target)
    if sum(_identity(r) == key for r in rows) > 1:
        raise ValueError("同标题出现重复原文，需先去重再绑定")
    if pending is not None and key in bindings:
        raise ValueError("已有绑定，请先读取原文后用 bind 更新")
    if data is None:
        if key not in bindings:
            raise ValueError("该条目没有生效的本体绑定")
        del bindings[key]
    else:
        concept = _validate(data, scope)
        concept.update(_links(manager, aid, wd, data))
        targets = {v["name"] for k, v in bindings.items() if k != key}
        for step in STEPS:
            if step in concept and concept[step] not in targets:
                raise ValueError(f"{step} 需要同一范围内其他已绑定的实体名")
        if "value" in concept and _fold(concept["value"]) not in _fold(target.text):
            raise ValueError("value 必须出现在来源正文中")
        names = set(map(_fold, _names(concept)))
        for k, other in bindings.items():
            if k == key:
                continue
            if names.intersection(map(_fold, _names(other))):
                raise ValueError("该范围已有同名实体或别名，不能自动合并")
            if set(concept["supersedes"]).intersection(other["supersedes"]):
                raise ValueError("同一历史诊断已被另一条记忆取代，请先核对现有绑定")
        bindings[key] = concept
    previous = old.get(key, {}).get("name")
    if previous and (data is None or bindings[key]["name"] != previous):
        for other, value in list(bindings.items()):
            if other == key:
                continue
            updated = dict(value)
            for step in STEPS:
                if updated.get(step) == previous:
                    if data is None:
                        updated.pop(step)
                    else:
                        updated[step] = bindings[key]["name"]
            bindings[other] = updated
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


def matched_name(needle, concept):
    # 让模型看到实际命中的称呼及其对应实体。只有规范名无法解释提问中的另一个称呼。
    for name in sorted(_names(concept), key=len, reverse=True):
        word = _fold(name)
        if word.isascii():
            if re.search(r"(?<![a-z0-9_])" + re.escape(word) + r"(?![a-z0-9_])", needle):
                return name
        elif word in needle:
            return name
    return ""


def matches(needle, concept):
    return bool(matched_name(needle, concept))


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
        for key in sorted(FIELDS):
            if key in concept:
                parts.append(f"{STEPS.get(key, key)}={concept[key]}")
        for relation, label in RELATIONS.items():
            for ref, token in concept[relation].items():
                log = recall.log_by_ref(manager._core_store(), wd, aid, ref)
                state = "" if log and log.key.hex() == token else "（原文已变，关系失效）"
                parts.append(f"{label} {ref}{state}")
        lines.append(" · ".join(parts))
    return "\n".join(lines) or "暂无生效的本体绑定。"


def correct(manager, aid, wd, scope, ref, base, content, value="", expected=""):
    """正文为提交点。先预写仅新指纹能使用的绑定，失败则恢复旧图。"""
    from dataclasses import replace

    if scope not in ("global", "project") or (scope == "project" and not wd):
        raise ValueError("纠正需要指定 global 或当前 project")
    content = content.removeprefix("- ").removeprefix(f"[{ref}] ").strip()
    if (
        not content
        or "\n" in content
        or "\r" in content
        or content.startswith(("#", "- ", "<!--", "~~~", "\x60\x60\x60"))
    ):
        raise ValueError("请提供单行正文，去掉标题、列表符和 ID")
    if not base or base != manager.memory_fingerprint(aid, scope, wd):
        raise ValueError(f'版本不符。先 memory_read(scope="{scope}")，再用 mode="correct", base="last_read" 原样填写。')
    body = ""
    recall = manager._core_recall()
    if scope == "project":
        body = manager.read_project_memory(aid, wd).strip()
        rows = list(recall.project_records(body))
    else:
        rows = list(recall.global_records(manager.memory_state(aid)))
        if manager._core_entries().strip_id_prefix(content) != content:
            raise ValueError("请去掉正文前的条目 ID")
    target = next((r for r in rows if r.ref == ref), None)
    if not target or any(r.text == content for r in rows):
        raise ValueError("条目不存在、内容未变化或与现有条目重复")
    if scope == "project" and body.count(target.text) != 1:
        raise ValueError("原文不唯一，请先按行核对")
    updated = replace(target, text=content)
    path = _path(manager, aid, wd, scope)
    stamp = revision(manager, aid, wd, scope)
    if expected and stamp != expected:
        raise ValueError("本体已更新，请刷新后再纠正")
    existing = _load(path, stamp)
    concept = existing.get(_identity(target))
    store = manager._core_store()
    old_graph = None
    if concept:
        # 历史证据不能自动替新结论背书。保留实体、别名、旧日志失效关系。
        revised: dict = dict(concept, evidence={})
        if "value" in revised and revised["value"] not in content:
            if not value:
                value = manager._core_policy().claim(updated, {})[1]
            if not value:
                raise ValueError("纠正属性时须提供正文中的新 value")
        if value:
            revised["value"] = value
        _validate(revised, scope)
        if "value" in revised and revised["value"] not in content:
            raise ValueError("value 必须出现在纠正后的正文中")
        live = {_identity(r) for r in rows}
        graph = {k: v for k, v in existing.items() if k in live}
        graph[_identity(updated)] = revised
        old_graph = path.read_text(encoding="utf-8")
        store._atomic_write(path, json.dumps({"version": 1, "bindings": graph}, ensure_ascii=False, indent=2) + "\n")
    try:
        if scope == "project":
            result = manager.write_memory_guarded(
                aid,
                scope,
                content,
                base=base,
                workdir=wd,
                before=target.text,
                snapshot=lambda: manager.snapshot_memory(aid, scope, wd),
            )
        else:
            result = manager.update_memory_entry(aid, ref, content, source={"kind": "correction"})
        if not result.get("ok"):
            raise ValueError(result.get("error", "修改失败"))
    except Exception:
        if old_graph is not None:
            store._atomic_write(path, old_graph)
        raise
    try:
        manager._core_feedback().corrected(manager, aid, wd, target, updated)
    except OSError, ValueError, TypeError:
        return f"{scope} {ref} 已纠正，反馈记录保存失败，请检查 feedback.json"
    return f"{scope} {ref} 已纠正，旧结论失效。"


def adapt_edit(manager, aid, wd, scope, mode, args):
    """把兼容模式中可唯一定位的单项改值交给同一条纠正路径。"""
    recall = manager._core_recall()
    text = str(args.get("content") or "").strip()
    if scope == "project" and mode == "patch":
        body, current = manager.read_versioned_project(aid, wd)
        before = str(args.get("before") or "")
        if not before or body.count(before) != 1:
            return None
        rows = list(recall.project_records(body))
        changed = list(recall.project_records(body.replace(before, text, 1)))
        if len(changed) != len(rows):
            return None
        pairs = [(r, t) for r, t in zip(rows, changed) if r != t]
        if len(pairs) != 1:
            return None
        row, updated = pairs[0]
        if (
            row.title != updated.title
            or row.ref != updated.ref
            or body.replace(before, text, 1) != body.replace(row.text, updated.text, 1)
        ):
            return None
    elif scope == "global" and mode == "update":
        from dataclasses import replace

        rows = list(recall.global_records(manager.memory_state(aid)))
        row = next((r for r in rows if r.ref == args.get("id")), None)
        if row is None or (args.get("section") and args["section"] != row.title):
            return None
        updated = replace(row, text=text)
        current = manager.memory_fingerprint(aid, scope)
    else:
        return None
    if row.text == updated.text:
        return None
    policy = manager._core_policy()
    if row.key not in resolve(manager, aid, wd, rows) and not (
        policy.claim(row, {})[0] and policy.claim(row, {})[0] == policy.claim(updated, {})[0]
    ):
        return None
    return correct(
        manager, aid, wd, scope, row.ref, str(args.get("base") or current), updated.text, str(args.get("value") or "")
    )


def append_bound(manager, aid, wd, content, section, data, base):
    """以项目正文为提交点。先校验并写入按新增正文指纹生效的图节点，原文提交失败则恢复。"""
    if not wd or not content or "\n" in content or "\r" in content:
        raise ValueError("仅支持当前项目的单行正文")
    store = manager._core_store()
    path = store.project_memory_path(wd, aid)
    graph = _path(manager, aid, wd, "project")
    recall = manager._core_recall()
    text, stamp = manager.read_versioned_project(aid, wd)
    if base and base != stamp:
        raise ValueError("项目版本不符，请重新读取")
    projected = store.insert_into_section(text, section, content) if section else (text + "\n" + content).strip()
    rows = list(recall.project_records(projected.strip()))
    targets = [row for row in rows if row.text == content.removeprefix("- ")]
    if len(targets) != 1 or any(row.text == targets[0].text for row in recall.project_records(text)):
        raise ValueError("需要新增唯一的一条项目记忆，已有正文请用 bind")
    row = targets[0]
    old = graph.read_text(encoding="utf-8") if graph.exists() else None
    bind(manager, aid, wd, "project", row.ref, stamp, data, pending=(projected, stamp))
    try:
        result = store.append_memory_file(
            path, content, section, limit=manager.memory_max_chars(aid)["project"], base=stamp
        )
        if not result.get("ok"):
            raise ValueError(result.get("error", "项目追加失败"))
    except Exception:
        if old is None:
            graph.unlink(missing_ok=True)
        else:
            store._atomic_write(graph, old)
        raise
    return f"已追加项目记忆 {row.ref} 并绑定 {data['name']}。"
