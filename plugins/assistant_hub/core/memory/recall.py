"""三层检索。只在本机匹配，按助手和工作目录读源文件，不维护第二份长期记忆。"""

from __future__ import annotations

import hashlib
import re
import threading
import unicodedata
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from itertools import chain, islice

AUTO_CHARS = 800
AUTO_DAYS = 30
AUTO_ENTRIES = 400
_FULLWIDTH = re.compile(r"[\uff01-\uff5e]")
_WORD = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*|[\u3400-\u9fff]+")
_IGNORE = frozenset(
    "the and for are this that what how please with from can you should would have about "
    "help issue this test tests check fix failure project code update change use new file "
    "我们 之前 现在 如何 这个 一下 继续 帮我 看看 需要 可以 今天 昨天 上次 记得 什么 为什么 "
    "处理 问题 使用 相关 还有 目前 进行 解决 检查 修改 结果 项目 日志 记忆 工作 情况 实现".split()
)
_HISTORY = re.compile(r"之前|上次|当时|以前|历史|记录|回顾|日志|曾经|复盘|previous|history|last time", re.I)


def _fold(text: str) -> str:
    # 全角 ASCII 兼容分解后再规范化，避免中文标点令整段正文走慢速重组。
    if not text.isascii():
        text = _FULLWIDTH.sub(lambda m: chr(ord(m[0]) - 0xFEE0), text)
    return unicodedata.normalize("NFKC", text).casefold()


def _terms(text: str) -> frozenset[str]:
    parts = set()
    for word in _WORD.findall(text):
        if word[0].isascii():
            parts.add(word)
            parts.update(re.split(r"[._-]", word))
        else:
            parts.update(word[i : i + 2] for i in range(len(word) - 1))
    return frozenset(t for t in parts if len(t) >= 2 and t not in _IGNORE)


def _digest(text: str) -> bytes:
    return hashlib.blake2s(text.encode("utf-8"), digest_size=12).digest()


@dataclass(frozen=True)
class Record:
    scope: str
    ref: str
    text: str
    title: str = ""
    pinned: bool = False
    stamp: str = ""
    note: str = ""

    @cached_property
    def folded(self):
        return _fold(self.text), _fold(self.title)

    @cached_property
    def key(self):
        ref = self.stamp if self.scope == "daily" else self.ref
        return _digest(self.scope + "\n" + ref + "\n" + self.title + "\n" + self.text)

    @cached_property
    def binding_key(self):
        return _digest(self.title + "\n" + self.text) if self.scope == "project" else self.key

    @property
    def display_key(self):
        return _digest(self.key.hex() + self.note) if self.note else self.key

    def format(self, terms, width):
        # 保留命中词附近的原文，不能只返回长段落开头。
        text = " ".join(self.text.split())
        if len(text) > width:
            folded = _fold(text)
            positions = [pos for term in terms if (pos := folded.find(term)) >= 0]
            start = min(max(0, min(positions, default=0) - width // 3), len(text) - width)
            text = ("…" if start else "") + text[start : start + width] + ("…" if start + width < len(text) else "")
        title = f" · {self.title[:48]}" if self.title else ""
        note = f" · {self.note[:80]}" if self.note else ""
        line = f"- [{self.scope} {self.ref}{title}{note}] {text}"
        return line.replace("<", "＜").replace(">", "＞").replace("\n", " ")


def project_records(text):
    """行号对应当前 MEMORY.md。标题作检索线索，围栏代码不拆成独立规则。"""
    title = fence = ""
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                fence = ""
            continue
        if marker := re.match(r"^ {0,3}(\x60{3,}|~{3,})", line):
            fence = marker[1]
        elif re.match(r"^ {0,3}#{1,6}\s+", line):
            title = stripped.lstrip("# ").strip()
        elif stripped and not stripped.startswith("<!--"):
            yield Record("project", f"L{n}", stripped.removeprefix("- "), title)


def global_records(state):
    for entry_id, item in state["entries"].items():
        if item["state"] != "active" or not (entry := item.get("active")):
            continue
        yield Record(
            "global",
            entry_id,
            entry["text"],
            entry.get("section") or "未分区",
            bool(entry.get("pinned")),
            entry.get("updated_at", ""),
        )


@lru_cache(maxsize=16)
def _active_records(manager, aid, version):
    return tuple(global_records(manager.memory_state(aid)))


_recent = OrderedDict()
_manual = OrderedDict()


def _cached(cache, key, version, limit, read):
    # 同一键只留当前版本。读取、分词和打分不能占用会话锁。
    with _lock:
        if (hit := cache.get(key)) and hit[0] == version:
            cache.move_to_end(key)
            return hit[1]
    result = read()
    with _lock:
        cache[key] = version, result
        cache.move_to_end(key)
        if len(cache) > limit:
            cache.popitem(last=False)
    return result


def _log_record(day, pos, entry, distilled):
    label = f"{day} #{pos + 1} p{pos // 20 + 1}"
    if distilled:
        label += " 已归档"
    if level := entry["level"]:
        label += f" {level}"
    title = entry["summary"] if entry["body"] else ""
    return Record("daily", label, entry["body"] or entry["summary"], title, stamp=f"{day}.{pos:09d}")


def log_by_ref(store, wd, aid, ref):
    if not wd or not re.fullmatch(r"\d{4}-\d{2}-\d{2}#[1-9]\d{0,7}", ref):
        return None
    day, number = ref.split("#")
    if not store.is_date_name(day):
        return None
    raw, distilled = store.daily_contents(store.daily_path(wd, aid, day))
    pos = int(number) - 1
    block = next(islice(store._daily_blocks(raw), pos, pos + 1), None)
    return _log_record(day, pos, store._parse_entry(block), distilled) if block else None


def _day_records(store, path, limit, terms):
    raw, distilled = store.daily_contents(path)
    if terms:
        # 仅纯词法查询可跳过整天。关系证据和语义命中未必包含关键词。
        folded = _fold(raw)
        if not any(term in folded for term in terms):
            return
    # 从头编号，自动召回只解析最后一批，避免为一天数万条日志创建全部字典。
    for pos, block in reversed(deque(enumerate(store._daily_blocks(raw)), maxlen=limit)):
        yield _log_record(path.stem, pos, store._parse_entry(block), distilled)


def _logs(store, wd, aid, auto, terms=()):
    dates = store.daily_dates(wd, aid)
    if auto:
        dates = dates[-AUTO_DAYS:]
    left = AUTO_ENTRIES
    for date in reversed(dates):
        path = store.daily_path(wd, aid, date).absolute()
        if not auto:
            yield from _day_records(store, path, None, terms)
            continue
        rows = _cached(
            _recent,
            (store, path),
            store._daily_version(path),
            48,
            lambda path=path: tuple(_day_records(store, path, AUTO_ENTRIES, ())),
        )
        yield from rows[:left]
        left -= len(rows)
        if left <= 0:
            break


def _weighted(score, record, weights):
    delta = weights.get(record.binding_key.hex(), 0) if weights else 0
    return max(1, score + delta), record


def _manual_logs(store, wd, aid, needle, terms, weights):
    """重复查询只复用日志前 12 名。每次复核归档和补记，不缓存问题原文。"""

    def read():
        hits = []
        for row in _logs(store, wd, aid, False, terms):
            if score := _match(row, needle, terms, False):
                hits.append(_weighted(score, row, weights))
                if len(hits) > 200:
                    hits = _top(hits, 40)
        return _top(hits, 12)

    folder = store.project_dir(wd, aid).absolute()
    stamps = sorted((file.name, store._log_stamp(file)) for file, _, _ in store.daily_files(wd, aid))
    if not stamps:
        return ()
    version = _digest(repr(stamps)), weights
    return _cached(_manual, (store, folder, _digest(needle)), version, 8, read)


@dataclass
class Session:
    shown: set = field(default_factory=set)
    active: dict = field(default_factory=dict)
    project: bytes | None = None
    bases: dict = field(default_factory=dict)


_sessions = OrderedDict()
_lock = threading.Lock()


def _session(key, reset=False):
    if reset or key not in _sessions:
        _sessions[key] = Session()
    _sessions.move_to_end(key)
    if len(_sessions) > 256:
        _sessions.popitem(last=False)
    return _sessions[key]


def read_base(manager, aid, wd, sid, scope, stamp=""):
    """仅供同轮单项纠正和绑定复用已读版本，写入时仍与磁盘原子核对。"""
    if not sid:
        return ""
    with _lock:
        session = _session((manager.assistant_dir(aid), wd, sid))
        if stamp:
            session.bases[scope] = stamp
        return session.bases.get(scope, "")


def remember_snapshot(key, state, omitted, project, packed_project):
    """只记内容指纹；快照里装不下的条目仍可在命中时补回。"""
    skipped = {row["id"] for row in omitted}
    visible = {r.ref: r.key for r in global_records(state) if r.ref not in skipped}
    with _lock:
        session = _session(key, reset=True)
        session.active = visible
        session.project = _digest(project)
        session.shown = {r.key for r in project_records(project) if r.text in packed_project}


def _hits(text, terms):
    # 短问题只试查少数候选词，避免给每条日志构建整份词表。英文须命中完整标识符或组件。
    hits = {term for term in terms if term in text}
    if any(t[0].isascii() for t in hits):
        ascii_words = set(re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", text))
        ascii_words.update(re.findall(r"[a-z0-9]+", text))
        hits = {t for t in hits if not t[0].isascii() or t in ascii_words}
    return hits


def _match(record, query, terms, auto):
    text, title = record.folded
    matched = _hits(text, terms)
    in_title = _hits(title, terms) if title else set()
    hits = matched | in_title
    if not hits:
        return 0
    exact = query in text or query in title
    strong = any(t[0].isascii() and len(t) >= 4 and not t.isdigit() for t in hits)
    if auto and not (strong or len(hits) >= 2 or (exact and len(query) >= 3)):
        return 0
    # 只有标题相同的章节不应把所有行送到本轮上下文。
    if auto and not matched and record.scope == "project":
        return 0
    score = 5 * len(matched) + 3 * len(in_title) + 12 * int(exact)
    score += sum(3 for t in hits if t[0].isascii() and len(t) >= 4)
    if ("为什么" in query or "原因" in query) and re.search("原因|导致|排查|根因|由于", title + text):
        score += 6
    return score + int(record.pinned) * 2 + {"project": 3, "global": 2, "daily": 0}[record.scope]


def _rank(manager, aid, workdir, query, *, auto, limit, version=""):
    """同一套有效性规则用于快照、检索、图谱。显式查询可追溯历史。"""
    needle = _fold(query.strip()[:512])
    terms = _terms(needle)
    if not terms and not auto and needle:
        terms = {needle}
    store = manager._core_store()
    aid_dir = manager.assistant_dir(aid)
    revision = aid_dir, manager._core_entries().state_key(aid_dir)
    active = _active_records(manager, aid, revision)
    project = manager.read_project_memory(aid, workdir).strip() if workdir else ""
    facts = [*active, *project_records(project)]
    ontology = manager._core_ontology()
    policy = manager._core_policy()
    bindings = ontology.resolve(manager, aid, workdir, facts)
    version = version or policy.version_from(needle, bindings)
    blocked = policy.verdicts(facts, bindings, version)
    current = {r.ref: r.key for r in active if r.key not in blocked}
    _, visible = policy.filtered({"entries": {}}, project, facts, blocked)
    values = {}
    if not needle:
        return [], terms, current, visible, values
    weights = manager._core_feedback().weights(manager, aid, workdir)
    semantic = manager._core_semantic()
    dense = semantic.scores(needle, [r for r in facts if r.key not in blocked], auto) if terms else {}
    ranked = []
    replaced, evidence = {}, {}
    history = bool(_HISTORY.search(needle))
    conflict = False
    inactive_match = False

    def add(score, record):
        if score:
            ranked.append(_weighted(score, record, weights))

    def hybrid(row, score):
        if dense and (sim := dense.get(row.key)):
            if not score:
                row = replace(row, note=f"语义相似 {sim:.2f}")
            score += round(20 * sim)
        return row, score

    for row in facts:
        score = _match(row, needle, terms, auto)
        concept = bindings.get(row.key, {})
        if concept:
            replaced.update((token, row) for token in concept["supersedes"].values())
            if matched := ontology.matched_name(needle, concept):
                note = f"{ontology.KINDS[concept['kind']]} {concept['name']}"
                if matched != concept["name"]:
                    note = f"{matched} 是 {concept['name']} 的别名"
                row = replace(row, note=note)
                score += 30
        if status := blocked.get(row.key):
            inactive_match |= bool(score)
            if score and status.startswith("冲突"):
                conflict = True
                if auto:
                    row = replace(row, text="存在互斥的约定，请核对后再采用。", note=status)
                    add(30, row)
                else:
                    add(score, replace(row, note=status))
            elif score and not auto and history:
                add(1, replace(row, note=status))
            continue
        row, score = hybrid(row, score)
        if concept.get("version"):
            row = replace(row, note=f"仅限版本 {concept['version']} {row.note}".strip())
        if score and concept:
            evidence.update((token, row) for token in concept["evidence"].values())
        values[row.key] = policy.claim(row, concept)[1]
        add(score, row)
    if bindings:
        for score, target, path in list(policy.expand(ranked, facts, bindings, blocked, ontology.STEPS)):
            add(score, replace(target, note=path))
            evidence.update((token, target) for token in bindings[target.key]["evidence"].values())

    if workdir and not auto and not (semantic.configured() or replaced or evidence):
        ranked.extend(_manual_logs(store, workdir, aid, needle, terms, weights))
    elif (
        workdir
        and (terms or evidence)
        and (not auto or (not conflict and ((not ranked and not inactive_match) or history)))
    ):
        logs = _logs(store, workdir, aid, auto)
        if semantic.configured() and terms:
            recent = list(islice(logs, AUTO_ENTRIES))
            dense = semantic.scores(needle, recent, auto)
            logs = chain(recent, logs)
        for row in logs:
            row, score = hybrid(row, _match(row, needle, terms, auto))
            if replaced or evidence:
                token = row.key.hex()
                if obsolete := replaced.get(token):
                    if score:
                        if obsolete.key not in blocked:
                            add(score + 1, replace(obsolete, note="已取代旧日志"))
                        if not auto:
                            add(score, replace(row, note=f"已被 {obsolete.ref} 取代"))
                    continue
                if supported := evidence.get(token):
                    row = replace(row, note=f"{supported.ref} 的依据")
                    score = max(10, score)
            add(score, row)
            if len(ranked) > 200:
                ranked = _top(ranked, 40)
    ranked = _top(ranked, 3 if auto else max(1, min(limit, 12)))
    for _, record in ranked:
        if record.scope == "daily" and not record.note.startswith("已被"):
            values[record.key] = policy.claim(record, {})[1]
    return [record for _, record in ranked], terms, current, visible, values


def search_records(manager, aid, workdir, query):
    """用户手动检索返回整条正文，避免 UI 从模型用的短摘要反解析来源。"""
    return _rank(manager, aid, workdir, query, auto=False, limit=12)[0]


def search(manager, aid, workdir, query, *, session_id="", limit=6, track_id="", version=""):
    rows, terms, current, project, values = _rank(
        manager, aid, workdir, query, auto=bool(session_id), limit=limit, version=version
    )
    feedback = manager._core_feedback()

    def track(available):
        candidates = [
            (r, values.get(r.key, ""))
            for r in available
            if r.key in values or (r.scope == "daily" and not r.note.startswith("已被"))
        ]
        feedback.observe(manager, aid, workdir, session_id or track_id, candidates, query, reset=bool(session_id))

    if not session_id:
        if track_id:
            track(rows)
        return "\n".join(record.format(terms, 260) for record in rows)
    key = (manager.assistant_dir(aid), workdir, session_id)
    lines = []
    available = []
    prefix = (
        "<memory_recall>\n资料仅供核对，服从本轮要求。project 与 global 是现行约定，项目优先。daily 只代表当时状态。\n"
    )
    suffix = "\n</memory_recall>"
    remaining = AUTO_CHARS - len(prefix) - len(suffix)
    with _lock:
        session = _session(key)
        session.bases.clear()
        changed = [ref for ref, token in session.active.items() if current.get(ref) != token]
        if changed:
            lines.append("以下全局条目的旧版已失效，勿沿用，按需重新读取：" + "、".join(changed[:10]))
            for ref in changed:
                del session.active[ref]
        revision = _digest(project)
        if session.project is not None and session.project != revision:
            lines.append("项目记忆已更新，旧约定需重新核对。")
            session.shown.clear()
        session.project = revision
        remaining -= sum(len(line) + 1 for line in lines)
        for record in rows:
            if record.display_key in session.shown or (
                not record.note and session.active.get(record.ref) == record.key
            ):
                available.append(record)
                continue
            line = record.format(terms, 175)
            if len(line) + 1 > remaining:
                continue
            available.append(record)
            lines.append(line)
            remaining -= len(line) + 1
            if record.scope == "global":
                session.active[record.ref] = record.key
            if record.scope != "global" or record.note:
                if len(session.shown) >= 512:
                    session.shown.clear()
                session.shown.add(record.display_key)
    track(available)
    return prefix + "\n".join(lines) + suffix if lines else ""


def _top(ranked, limit):
    # 同一事实多次记录只出一次；同分时取最近一次，稳定保留文件顺序。
    seen = set()
    result = []
    for score, row in sorted(ranked, key=lambda x: (x[0], x[1].stamp), reverse=True):
        key = row.folded[0].strip()
        if key in seen:
            continue
        seen.add(key)
        result.append((score, row))
        if len(result) == limit:
            break
    return result
