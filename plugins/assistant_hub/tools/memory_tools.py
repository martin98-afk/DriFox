# -*- coding: utf-8 -*-
"""memory_tools.py — memory_read / memory_write（记忆体系专用工具）

照抄 WorkBuddy 的记忆读写角色（它用通用 Edit 工具，DriFox 因沙箱收口为专用工具）：
- memory_read：读全局记忆 / 项目记忆 / 项目日志（按日期）。无参返回概览。
- memory_write：写全局记忆 / 项目记忆（mode=append 末尾追加；整体替换带
  乐观锁 base + 收缩确认 consolidate + 锁内快照）/ 当日日志（追加）。

路径来源：tool_ctx["workdir"]（会话工作目录）与 manager 助手目录；
不经沙箱（工具自身就是记忆边界的实现者）。

manager 取用：优先 sys.modules 的共享实例；缺失期（tools 热重载按
module_prefixes 摘除后、下一轮 hook 尚未重建）经 hooks 文件桥接重建——
工具文件受 AST 安全网限制不能直写 sys.modules（dataclass 模块必须注册
才能加载），而 hooks/inject_assistant.py 有注册权。

开关：Assistant.memory_enabled（默认开）。关闭时写返回暂停提示，读仍可用
（避免残存记忆无法查看/清理）。
"""

import importlib.util
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional
from uuid import uuid4

from drifox_zero.sdk import ToolResult

_MANAGER_MODULE_NAME = "assistant_hub_manager"
_HOOKS_PATH = Path(__file__).resolve().parent.parent / "hooks" / "inject_assistant.py"

_GROUP = "助手记忆"

# 写并发保护：同 (进程内) 文件锁在 store 层；这里加一层短退避重试兜 Windows 句柄
_WRITE_RETRY = 3

# 单条记忆的软阈值：超过只提醒不拒写（碎片化条目才好压缩和重定位）
_ENTRY_HINT_CHARS = 150

# 只拦截高置信度的明文凭据，错误回执不能包含原文。
_SECRET = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    r"|\b(?:sk-(?:proj-)?|gh[pousr]_|github_pat_)[a-zA-Z0-9_-]{20,}"
    r"|\bBearer\s+[a-zA-Z0-9_.+/=-]{16,}"
    r"|(?:api[_-]?key|access[_-]?token|password|密码|密钥)\s*['\"]?\s*[:=：]\s*['\"]?[\w./+=-]{12,}",
    re.IGNORECASE,
)

# 窗口期桥接缓存（不写 sys.modules：AST 安全网限制；注册在 hooks 文件内完成）
_bridge_mod: Optional[Any] = None
_bridge_lock = threading.Lock()


def _load_manager_via_bridge():
    """热重载窗口期兜底：经 hooks 文件重建共享 manager（mtime 自检缓存桥接）。

    窗口成因：tools 热重载按 module_prefixes 摘除 assistant_hub_manager，
    而工具文件禁止直写 sys.modules（AST 安全网）。hooks 的 _ensure_manager_module
    有注册权（且带 mtime 自检），exec 其调用即可恢复共享实例。
    """
    global _bridge_mod
    try:
        mtime = _HOOKS_PATH.stat().st_mtime
    except OSError:
        mtime = 0.0
    bridge = _bridge_mod
    if bridge is not None and getattr(bridge, "_bridge_mtime", -1.0) >= mtime:
        return bridge
    with _bridge_lock:
        bridge = _bridge_mod
        if bridge is not None and getattr(bridge, "_bridge_mtime", -1.0) >= mtime:
            return bridge
        try:
            spec = importlib.util.spec_from_file_location("_ah_memory_tools_bridge", str(_HOOKS_PATH))
            if spec is None or spec.loader is None:
                return None
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except Exception:
            return None
        setattr(module, "_bridge_mtime", mtime)
        _bridge_mod = module
        return module


def _get_manager():
    """取共享 manager；sys.modules 缺失（热重载窗口期）时经 hooks 桥接重建。"""
    mod = sys.modules.get(_MANAGER_MODULE_NAME)
    if mod is None:
        bridge = _load_manager_via_bridge()
        if bridge is None:
            return None
        try:
            return bridge._get_manager()
        except Exception:
            return None
    try:
        return mod.AssistantManager.get_instance()
    except Exception:
        return None


def _over_quota_hint(mgr, aid: str, scope: str, section: str, over: int, lim: int) -> str:
    """超限拒绝时的可执行指引：点名最长的几条（带 id）+ 给出删条命令。

    模型对整篇字数不敏感，对「删第 3 条」这种具体动作才一次做对；
    只给「超了 120 字」会引发反复重写整篇。按 id 删是唯一真相路径。
    """
    lines = [f"写入被拒绝：超出 {over} 字（上限 {lim}）。"]
    if scope == "global" and section:
        try:
            entries = mgr.memory_section_entries(aid, section)
        except Exception:
            entries = []
        if entries:
            longest = sorted(entries, key=lambda e: -int(e.get("chars") or 0))[:3]
            lines.append(f"「{section}」现有 {len(entries)} 条，最长的几条：")
            for e in longest:
                lines.append(f"  {e['id']}·{e['chars']}字：{e['preview']}")
            lines.append(
                "不必重写全文：先腾空间再一次写好就行。\n"
                "  a) 删一条：memory_write(scope=global, mode=delete, id=<条目 id>)\n"
                "  b) 合并语义重复的两条：memory_write(scope=global, mode=merge, ids=[id1, id2], content=<合并后的正文>)"
            )
    if len(lines) == 1:
        lines.append("先 memory_read 读全文，合并去重、删过时条目后再写。")
    return "\n".join(lines)

def _paused() -> ToolResult:
    return ToolResult(True, content="记忆功能已暂停。已有内容会保留，但现在不能写入。请在助手中心开启记忆开关。")


def _resolve_aid(mgr, tool_ctx) -> str:
    """记忆归属助手：按工具执行会话解析（override 优先，否则主助手）。"""
    sid = ""
    try:
        sid = str((tool_ctx or {}).get("session_id") or "")
    except Exception:
        sid = ""
    try:
        # 与注入钩子一致；历史会话映射可能仍指向已经取消的临时助手。
        if hasattr(mgr, "get_session_override"):
            return mgr.get_session_override(sid) or mgr.active_id()
        return mgr.resolve_session_aid(sid)
    except Exception:
        return mgr.active_id()


def _workdir(tool_ctx) -> str:
    try:
        return str((tool_ctx or {}).get("workdir") or "")
    except Exception:
        return ""


def _enabled_or_reload(mgr, aid: str, a) -> bool:
    """记忆开关判定：内存 False 时重读盘一次（热重载窗口期实例内存/盘分歧防御）。"""
    if a is not None and getattr(a, "memory_enabled", False):
        return True
    try:
        mgr.reload_from_disk()
    except Exception:
        return False
    a2 = mgr.get(aid)
    return a2 is not None and getattr(a2, "memory_enabled", False)


# ── memory_read ──────────────────────────────────────────


def _to_int(v, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


_LOG_LEVEL_SET = {"DEBUG", "INFO", "WARNING", "ERROR"}


def _parse_levels(v) -> "List[str] | str":
    """level 参数（逗号分隔，大小写/中文逗号容错）→ 等级列表；非法时返回错误文案。"""
    raw = str(v or "").strip()
    if not raw:
        return []
    out = [s.strip().upper() for s in raw.replace("，", ",").split(",") if s.strip()]
    bad = [s for s in out if s not in _LOG_LEVEL_SET]
    if bad:
        return f"非法等级: {','.join(bad)}（可选 DEBUG/INFO/WARNING/ERROR，逗号分隔）"
    return out


def _memory_page(text, page, size):
    """超长文档可逐页读完，最后一页不再静默丢失。"""
    size = min(8000, max(512, size))
    if len(text) <= size:
        return text
    pages = (len(text) + size - 1) // size
    page = max(1, min(pages, _to_int(page, 1)))
    start = (page - 1) * size
    more = f"下一页加 page={page + 1}，" if page < pages else ""
    return f"（全文 {len(text)} 字，第 {page}/{pages} 页，{more}请勿用单页覆盖全文）\n" + text[start : start + size]


def _review_args(mgr, tool_ctx):
    # 老版 manager 没有分页核对能力，热更新窗口期保持原始签名。
    if not hasattr(mgr, "distill_batch_size"):
        return {}
    return {"review_session": str((tool_ctx or {}).get("session_id") or "")}


def _notice(mgr, aid, wd, scope, ref=""):
    if not hasattr(mgr, "memory_read_notice"):
        return ""
    return mgr.memory_read_notice(aid, wd, scope, ref)


def _read_impl(tool_ctx, **kw) -> ToolResult:
    mgr = _get_manager()
    if mgr is None:
        return ToolResult(False, error="assistant_manager 不可用")
    aid = _resolve_aid(mgr, tool_ctx)
    if not aid or not mgr.has(aid):
        return ToolResult(True, content="当前没有激活的助手。")
    scope = str(kw.get("scope") or "").strip().lower()
    date = str(kw.get("date") or "").strip()
    wd = _workdir(tool_ctx)

    try:
        if scope == "quality":
            return ToolResult(True, content=mgr.memory_quality(aid, wd))
        if scope == "ontology":
            return ToolResult(True, content=mgr.memory_ontology(aid, wd))
        if scope == "recall" or (not scope and kw.get("search")):
            query = str(kw.get("search") or "").strip()
            if not query:
                return ToolResult(False, error="recall 请提供 search，使用主题、错误标识或关键词")
            if not mgr.get(aid).memory_enabled:
                return _paused()
            hits = mgr.recall_memory(
                aid,
                wd,
                query,
                limit=_to_int(kw.get("limit"), 6),
                track_id=str((tool_ctx or {}).get("session_id") or ""),
                version=str(kw.get("version") or ""),
            )
            if not hits:
                return ToolResult(True, content="未命中相关记忆，可换用项目术语或错误标识检索。")
            return ToolResult(True, content="相关记忆（按相关性，daily 仅代表当时状态，p 为页码）\n" + hits)
        if scope == "sections":
            sections = mgr.memory_sections(aid)
            if not sections:
                return ToolResult(
                    True,
                    content="当前没有定义分区：全局记忆为自由格式，内容直接按 ## 标题组织即可。",
                )
            quotas = mgr.memory_section_quotas(aid)
            ratio = mgr.memory_tone_ratio(aid)
            total = mgr.memory_max_chars(aid)["global"]
            emo = total * ratio // 100
            lines = [
                f"全局记忆分区（感性占 {ratio}%：感性池 {emo} 字 / 理性池 {total - emo} 字，同侧各区平分）",
                "",
            ]
            for s in sections:
                name = str(s.get("name") or "")
                tone = "感性" if str(s.get("tone") or "") == "emotional" else "理性"
                detail = str(s.get("detail") or s.get("hint") or "").strip()
                lines.append(f"- {name}（{tone}区，配额 {quotas.get(name, 0)}）")
                if detail:
                    lines.append(f"  {detail}")
                # 逐条账目：让「超限删哪条」成为可执行动作，而不是让模型去数行
                try:
                    entries = mgr.memory_section_entries(aid, name)
                except Exception:
                    entries = []
                if entries:
                    chips = "；".join(f"{e['id']}·{e['chars']}字" for e in entries[:12])
                    if len(entries) > 12:
                        chips += f"；…共 {len(entries)} 条"
                    lines.append(f"  现有 {len(entries)} 条：{chips}")
            over = mgr.memory_section_usage(aid)
            if over:
                lines.append("")
                lines.append(
                    "⚠ 已超配额："
                    + "、".join(f"{o['name']} {o['chars']}/{o['quota']}" for o in over)
                )
            lines.append("")
            lines.append("归属判定：改变做事方式进理性区，改变我对这个人或对自己位置的看法进感性区。")
            lines.append("配额是上限不是任务：写不满就空着；超配额先合并同义条目再删过时内容。")
            return ToolResult(True, content="\n".join(lines))
        if kw.get("id") and scope != "global":
            return ToolResult(False, error="按 id 读取仅支持 scope=global")
        if scope == "global":
            entry_id = str(kw.get("id") or "").strip()
            if entry_id:
                stamp = ""
                if hasattr(mgr, "read_versioned_entry"):
                    item, stamp = mgr.read_versioned_entry(aid, entry_id)
                else:
                    item = mgr.memory_state(aid)["entries"].get(entry_id)
                if not item or item["state"] != "active":
                    return ToolResult(False, error=f"条目 {entry_id} 不存在或已停用")
                entry = item["active"]
                body = f"## {entry.get('section') or '未分区'}\n- [{entry_id}] {entry['text']}"
                if stamp:
                    sid = str((tool_ctx or {}).get("session_id") or "")
                    mgr._core_recall().read_base(mgr, aid, wd, sid, scope, stamp)
                    body += (
                        f"\n纠正用 mode=correct, id={entry_id}, base=last_read，content 只写单行正文。\n(base: {stamp})"
                    )
                return ToolResult(True, content=_notice(mgr, aid, wd, scope, entry_id) + body)
            lim = mgr.memory_max_chars(aid)["global"]
            if hasattr(mgr, "read_versioned_global"):
                text, fp, used = mgr.read_versioned_global(aid)
            else:
                text = mgr.read_global_memory(aid).strip()
                used = int(mgr.memory_usage_chars(aid)["global"])
                fp = mgr.memory_fingerprint(aid, "global")
            if hasattr(mgr, "_core_recall"):
                mgr._core_recall().read_base(mgr, aid, wd, str((tool_ctx or {}).get("session_id") or ""), scope, fp)
            text = _memory_page(text, kw.get("page"), lim * 2)
            budget = f"（纠正单条用 mode=correct，base 填 last_read。上限 {lim}，已用 {used}，剩 {max(0, lim - used)} 字；已用含标题、条目 id 和换行）"
            if used > lim:
                budget += "\n**ACTION REQUIRED**：全局记忆已超上限，先合并去重或按 id 删过时条目再写。"
            return ToolResult(
                True,
                content=(_notice(mgr, aid, wd, scope) + (text or "（全局记忆为空）") + f"\n{budget}\n(base: {fp})"),
            )
        if scope == "project":
            if not wd:
                return ToolResult(True, content="当前没有设置工作目录，无法读取项目记忆。")
            lim = mgr.memory_max_chars(aid)["project"]
            if hasattr(mgr, "read_versioned_project"):
                text, fp = mgr.read_versioned_project(aid, wd)
            else:
                text = mgr.read_project_memory(aid, wd).strip()
                fp = mgr.memory_fingerprint(aid, "project", wd)
            if hasattr(mgr, "_core_recall"):
                mgr._core_recall().read_base(mgr, aid, wd, str((tool_ctx or {}).get("session_id") or ""), scope, fp)
            text = _memory_page(text, kw.get("page"), lim)
            return ToolResult(
                True, content=(_notice(mgr, aid, wd, scope) + (text or "（项目记忆为空）") + f"\n(base: {fp})")
            )
        if scope == "daily":
            if not wd:
                return ToolResult(True, content="当前没有设置工作目录，无法读取项目日志。")
            levels = _parse_levels(kw.get("level"))
            if isinstance(levels, str):
                return ToolResult(False, error=levels)
            from_d = str(kw.get("from_date") or "").strip()
            to_d = str(kw.get("to_date") or "").strip()
            search = str(kw.get("search") or "").strip()
            summary_only = bool(kw.get("summary_only"))
            has_filter = bool(levels or search or summary_only or from_d or to_d)
            if (date and (from_d or to_d)) or (from_d and to_d and from_d > to_d):
                return ToolResult(False, error="date 与 from/to 互斥；from 不得晚于 to")
            if date and not has_filter:
                # 单日全文（条目分页：防长日志整块砸上下文）
                page = _to_int(kw.get("page"), 1)
                r = mgr.read_daily_paged(aid, wd, date, page=page, **_review_args(mgr, tool_ctx))
                if not r.get("ok"):
                    if r.get("error") == "not_found":
                        return ToolResult(True, content=f"（{date} 无日志）")
                    return ToolResult(False, error=f"读日志失败: {r.get('error')}")
                head = f"{date}（第 {r['page']}/{r['pages']} 页，共 {r['total']} 条）"
                if r.get("distilled"):
                    head += " · 已蒸馏"
                body = str(r.get("content") or "")
                if r["pages"] > 1 and r["page"] < r["pages"]:
                    body += f"\n\n（后续还有内容：翻页加 page={r['page'] + 1}，共 {r['pages']} 页）"
                return ToolResult(True, content=f"{head}\n\n{body}")
            if date or has_filter:
                # 运维查询模式：日期范围 + 等级 + 搜索 + 仅摘要，跨天条目流分页（时间线正序，含已蒸馏）
                try:
                    r = mgr.query_daily(
                        aid,
                        wd,
                        from_date=from_d or date,
                        to_date=to_d or date,
                        levels=levels,
                        search=search,
                        summary_only=summary_only,
                        page=_to_int(kw.get("page"), 1),
                    )
                except ValueError as e:
                    return ToolResult(False, error=str(e))
                if not r.get("ok"):
                    return ToolResult(False, error=f"查询日志失败: {r.get('error')}")
                cond = [f"{from_d or date or '最早'}~{to_d or date or '今天'}"]
                if levels:
                    cond.append("等级 " + ",".join(levels))
                if search:
                    mode = "正则" if r.get("search_mode") == "regex" else "子串"
                    cond.append(f"搜索「{search}」（{mode}）")
                if summary_only:
                    cond.append("仅摘要")
                stat = f"命中 {r['matched']}/{r['total']} 条 · 第 {r['page']}/{r['pages']} 页"
                if r.get("days"):
                    stat += f" · 涉及 {len(r['days'])} 天"
                if r["pages"] > 1 and r["page"] < r["pages"]:
                    stat += f"（翻页加 page={r['page'] + 1}）"
                head = f"日志查询（{' · '.join(cond)}）：{stat}"
                body = str(r.get("content") or "")
                if not body:
                    return ToolResult(True, content=f"{head}（无命中）")
                return ToolResult(True, content=f"{head}\n\n{body}")
            # 近期索引：limit 可调（默认 7，上限 90，防日多被截）
            limit = min(max(_to_int(kw.get("limit"), 7), 1), 90)
            items = mgr.list_daily(aid, wd, limit=limit)
            if not items:
                return ToolResult(True, content="（暂无工作日志）")
            lines = [f"近期工作日志（读某天全文加 date=YYYY-MM-DD，长日志翻页加 page=N；本列前 {len(items)} 天）："]
            for it in items:
                tag = " · 已蒸馏" if it.get("distilled") else ""
                lines.append(f"- {it['date']}（{it['chars']} 字{tag}）")
            return ToolResult(True, content="\n".join(lines))
        # 无 scope：概览
        paths = mgr.memory_paths(aid, wd)
        lines = [f"全局记忆：{paths.get('global')}（{len(mgr.read_global_memory(aid).strip())} 字）"]
        if wd:
            lines.append(f"项目记忆：{paths.get('project')}（{len(mgr.read_project_memory(aid, wd).strip())} 字）")
            items = mgr.list_daily(aid, wd, limit=90)
            daily = "、".join(
                (f"{it['date']}（{it['chars']} 字）" if not it.get("distilled") else f"{it['date']}（已蒸馏）")
                for it in items
            )
            lines.append("日志：" + (daily or "（无）"))
        else:
            lines.append("项目记忆：（当前无工作目录）")
        return ToolResult(True, content="\n".join(lines))
    except Exception as e:
        return ToolResult(False, error=f"读取记忆失败: {e}")


# ── 全局记忆分区校验诊断（写失败时回传给模型的结构化说明）──


def _section_diag_text(diag: dict, mode: str = "replace") -> str:
    """把 validate_global_sections 的诊断结构渲染成模型可照着改的文本。"""
    names = diag.get("sections") or []
    lines = ["写入被拒绝：全局记忆结构与分区不符。"]
    if diag.get("reason"):
        lines.append(f"原因：{diag['reason']}")
    lines.append(f"可用分区（逐字照抄，禁自建）：{'、'.join(names)}")
    unknown = diag.get("unknown_titles") or []
    if unknown:
        lines.append("清单外标题（需重分配或删除其条目）：")
        for u in unknown:
            line = f"第 {u['line_no']} 行：" if u.get("line_no") else ""
            lines.append(f"  {line}## {u.get('title')}（{u.get('count')} 条）")
            for p in u.get("preview") or []:
                lines.append(f"    {p}")
    hb = diag.get("header_in_block") or []
    if hb:
        lines.append("分区块内的 # 小节（改为 - 条目或并入上级）：")
        for h in hb:
            lines.append(f"  第 {h.get('line_no')} 行「{h.get('line')}」（位于 ## {h.get('section')}）")
    if diag.get("preamble_bullets"):
        lines.append(f"分区外总述区有 {diag['preamble_bullets']} 条 - 条目：必须搬进某个分区或删除。")
    if diag.get("empty_entries"):
        lines.append("全文没有任何 - 条目：内容必须写成条目，不能是散文。")
    counts = diag.get("counts") or {}
    if counts:
        lines.append("当前分区计数：" + "、".join(f"{k} {v}" for k, v in counts.items()))
    if diag.get("skeleton"):
        lines.append("兜底骨架（照填也能通过）：")
        lines.append(diag["skeleton"].rstrip())
    lines.append(
        "改完用 mode=replace 重交；仍不确定可先 dry_run=true 只校验。"
        "任何条目都归不进分区时，删掉它即可通过校验（不要自建分区）。"
    )
    return "\n".join(lines)


def _counts_text(diag: dict) -> str:
    parsed = diag.get("parsed") or {}
    counts: dict = {}
    for blk in parsed.get("blocks") or []:
        n = sum(1 for ln in blk.get("lines") or [] if ln.strip().startswith("- "))
        counts[blk.get("name")] = n
    return "、".join(f"{k} {v}" for k, v in counts.items()) or "（空）"


# ── memory_write ─────────────────────────────────────────


_PREVIEW_PREFIX = "dryrun_"
_PREVIEW_TTL = 600
_PREVIEW_LIMIT = 128
_DRAFT_MAX_BYTES = 1024 * 1024
_preview_lock = threading.Lock()


@dataclass
class _Draft:
    owner: tuple
    path: Path
    base: str
    expires: float
    timer: threading.Timer
    consolidate: bool = False
    approved: bytes | None = None


_previews: dict[str, _Draft] = {}


def _discard_draft(draft_id):
    draft = _previews.pop(draft_id)
    draft.timer.cancel()
    try:
        if draft.path.parent.resolve() == draft.path.parent:
            draft.path.unlink(missing_ok=True)
    except (OSError, RuntimeError):
        pass


def _expire_draft(draft_id):
    with _preview_lock:
        if draft_id in _previews:
            _discard_draft(draft_id)


def _draft_result(result, draft_id, draft):
    retry = ("正式记忆版本已变：请读取新版本，基于新版本重新创建草稿。"
             if not result.success and result.error.startswith("版本冲突")
             else f'用 edit / multi_edit 修改草稿后调用 memory_write(id="{draft_id}", dry_run=true) 复检。')
    data = {"id": draft_id, "path": str(draft.path)}
    detail = f"\n草稿 ID：{draft_id}（创建后 10 分钟有效）\n草稿文件：{draft.path}\n{retry}"
    if not result.success:
        return ToolResult(False, error=result.error + detail, data=data)
    confirm = f'确认写入（含上述删除）时调用 memory_write(id="{draft_id}")，只传 id。'
    return ToolResult(True, content=result.content + detail + "\n" + confirm, data=data)


def _run_draft(tool_ctx, mgr, aid, kw):
    wd = _workdir(tool_ctx)
    owner = (mgr, aid, str((tool_ctx or {}).get("session_id") or ""), wd)
    draft_id = str(kw.get("id") or "").strip()
    existing = draft_id.startswith(_PREVIEW_PREFIX)
    recheck = kw.get("dry_run") is True
    if existing and set(kw) - ({"id", "dry_run"} if recheck else {"id"}):
        return ToolResult(False, error="确认只传 id；复检传 id 和 dry_run=true，不要重传正文或 base。")
    if not existing:
        scope = str(kw.get("scope") or "").strip().lower()
        mode = str(kw.get("mode") or "replace").strip().lower()
        if scope != "global" or mode != "replace" or set(kw) - {
            "scope", "mode", "content", "dry_run", "base", "confirm", "consolidate"
        }:
            return ToolResult(False, error="新建 dry_run 草稿仅支持 global replace 参数。")
        text = str(kw.get("content") or "").strip()
        if any(_SECRET.search(str(value)) for value in kw.values()):
            return ToolResult(False, error="检测到疑似明文凭据，未创建草稿。请先去除敏感值。")
        raw = text.encode("utf-8")
        if len(raw) > _DRAFT_MAX_BYTES:
            return ToolResult(False, error="草稿超过 1 MiB，未创建草稿。")
        if not wd or not Path(wd).is_dir():
            return ToolResult(False, error="dry_run 草稿需要有效的会话工作目录。")

    with _preview_lock:
        now = time.monotonic()
        for key in [key for key, item in _previews.items() if item.expires <= now]:
            _discard_draft(key)
        if existing:
            draft = _previews.get(draft_id)
            if draft is None or draft.owner != owner:
                return ToolResult(False, error="草稿 ID 无效、已过期或已使用，请在当前会话重新 dry_run。")
        else:
            if len(_previews) >= _PREVIEW_LIMIT:
                return ToolResult(False, error="待处理草稿过多，请先完成已有草稿或等待过期。")
            base = str(kw.get("base") or "").strip() or mgr.memory_fingerprint(aid, "global")
            draft_id = _PREVIEW_PREFIX + uuid4().hex
            folder = Path(wd).resolve() / ".drifox-memory-drafts"
            if folder.resolve() != folder:
                return ToolResult(False, error="草稿目录不能重定向到其他路径。")
            folder.mkdir(mode=0o700, exist_ok=True)
            path = folder / f"{draft_id}.md"
            with path.open("xb") as stream:
                stream.write(raw)
            timer = threading.Timer(_PREVIEW_TTL, _expire_draft, args=(draft_id,))
            timer.daemon = True
            draft = _Draft(owner, path, base, now + _PREVIEW_TTL, timer, bool(kw.get("consolidate")))
            _previews[draft_id] = draft
            timer.start()
        if recheck:
            draft.approved = None
        if draft.path.resolve() != draft.path:
            draft.approved = None
            return ToolResult(False, error="草稿路径已重定向，请重新创建草稿。")
        with draft.path.open("rb") as stream:
            raw = stream.read(_DRAFT_MAX_BYTES + 1)
        if len(raw) > _DRAFT_MAX_BYTES:
            draft.approved = None
            return _draft_result(ToolResult(False, error="草稿超过 1 MiB。"), draft_id, draft)
        if not recheck and (draft.approved is None or draft.approved != raw):
            draft.approved = None
            return _draft_result(ToolResult(False, error="草稿未通过预检或通过后已修改，不能写入。"), draft_id, draft)
        try:
            content = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return _draft_result(ToolResult(False, error="草稿必须使用 UTF-8 编码。"), draft_id, draft)
        result = _write_memory(tool_ctx, mgr, aid, scope="global", mode="replace", content=content,
                               base=draft.base, dry_run=recheck, confirm=True, consolidate=draft.consolidate)
        if recheck and result.success:
            draft.approved = raw
        if not recheck and result.success:
            _discard_draft(draft_id)
            return result
        return _draft_result(result, draft_id, draft)


def _write_impl(tool_ctx, **kw) -> ToolResult:
    mgr = _get_manager()
    if mgr is None:
        return ToolResult(False, error="assistant_manager 不可用")
    aid = _resolve_aid(mgr, tool_ctx)
    if not aid or not mgr.has(aid):
        return ToolResult(True, content="当前没有激活的助手。")
    a = mgr.get(aid)
    if not _enabled_or_reload(mgr, aid, a):
        return _paused()

    draft_id = str(kw.get("id") or "").strip()
    if kw.get("dry_run") or draft_id.startswith(_PREVIEW_PREFIX):
        try:
            return _run_draft(tool_ctx, mgr, aid, kw)
        except (OSError, RuntimeError, ValueError) as exc:
            return ToolResult(False, error=f"草稿操作失败：{exc}")
    return _write_memory(tool_ctx, mgr, aid, **kw)


def _write_memory(tool_ctx, mgr, aid, **kw) -> ToolResult:
    scope = str(kw.get("scope") or "").strip().lower()
    content = str(kw.get("content") or "").strip()
    if any(_SECRET.search(str(value)) for value in kw.values()):
        return ToolResult(False, error="检测到疑似明文凭据，未写入。请去除敏感值，仅保留配置项名和处理方法。")
    is_mark = scope == "daily" and bool(kw.get("mark_distilled"))
    # 与公开 schema 一致。旧调用携带 base 或 dry_run 时仍为整篇替换。
    default_mode = "replace" if kw.get("base") or kw.get("dry_run") or kw.get("consolidate") else "append"
    if scope == "project" and kw.get("concept") is not None:
        default_mode = "append"
    mode = str(kw.get("mode") or default_mode).strip().lower()
    if kw.get("dry_run") and (scope != "global" or mode != "replace"):
        return ToolResult(False, error="dry_run 只支持 global replace，本次未写入")
    if mode in ("correct", "bind", "unbind", "append") and kw.get("base") == "last_read":
        sid = str((tool_ctx or {}).get("session_id") or "")
        kw["base"] = mgr._core_recall().read_base(mgr, aid, _workdir(tool_ctx), sid, scope)
        if not kw["base"]:
            return ToolResult(False, error=f"本轮尚未读取该层版本，请先 memory_read(scope={scope})")
    if mode in ("correct", "feedback"):
        wd, ref = _workdir(tool_ctx), str(kw.get("id") or "")
        try:
            if mode == "correct":
                msg = mgr.correct_memory(
                    aid, wd, scope, ref, str(kw.get("base") or ""), content, str(kw.get("value") or "")
                )
            else:
                sid = str((tool_ctx or {}).get("session_id") or "")
                msg = mgr._core_feedback().report(mgr, aid, wd, sid, scope, ref, str(kw.get("outcome") or ""))
            return ToolResult(True, content=msg)
        except (ValueError, OSError, TypeError, KeyError) as exc:
            return ToolResult(False, error=f"记忆操作失败：{exc}")
    if mode in ("bind", "unbind"):
        concept = kw.get("concept") if mode == "bind" else None
        if mode == "bind" and not isinstance(concept, dict):
            return ToolResult(False, error="bind 需要 concept 对象")
        if content:
            return ToolResult(False, error="绑定关系不修改正文，请分开写入")
        try:
            msg = mgr.bind_memory_concept(
                aid, _workdir(tool_ctx), scope, str(kw.get("id") or ""), str(kw.get("base") or ""), concept
            )
            return ToolResult(True, content=msg)
        except (ValueError, TypeError, OSError, KeyError) as exc:
            return ToolResult(False, error=f"本体绑定失败：{exc}")
    if kw.get("concept") is not None and (
        scope != "project" or mode != "append" or not isinstance(kw["concept"], dict)
    ):
        return ToolResult(False, error="concept 仅适用于 bind 或单条 project append")
    if mode == "patch" and (scope != "project" or not kw.get("before") or not kw.get("base")):
        return ToolResult(False, error="项目 patch 需要 before 原文及上次读到的 base")
    if scope == "daily" and kw.get("mode") and mode != "append":
        return ToolResult(False, error="每日日志仅支持追加和蒸馏打标")
    if scope == "project" and mode not in ("append", "replace", "patch"):
        return ToolResult(False, error="项目记忆仅支持 append、patch 或 replace")
    if not content and not is_mark and not (scope == "global" and mode in ("delete", "plan")):
        return ToolResult(False, error="content 不能为空")
    wd = _workdir(tool_ctx)

    def _retry(fn):
        last: Optional[Exception] = None
        for i in range(_WRITE_RETRY):
            try:
                return fn()
            except OSError as e:
                last = e
                time.sleep(0.05 * (i + 1))
        raise last  # type: ignore[misc]

    try:
        if scope in ("global", "project"):
            if scope == "project" and not wd:
                return ToolResult(True, content="当前没有设置工作目录，无法写项目记忆。")
            lim = mgr.memory_max_chars(aid)[scope]
            label = "全局" if scope == "global" else "项目"
            if mode not in ("replace", "append", "delete", "update", "merge", "plan", "patch"):
                return ToolResult(
                    False,
                    error=(
                        "mode 必须是 append（新增一条）/ update（按 id 改）/ delete（按 id 软删）"
                        " / merge（多条合并）/ plan（批量整理）/ replace（整篇替换）"
                    ),
                )
            err = _validate_v2_args(kw)
            if err:
                return ToolResult(False, error=err)
            section = str(kw.get("section") or "").strip()
            if "\n" in section or "\r" in section:
                return ToolResult(False, error="分区名只能占一行")
            if mode == "append" and kw.get("concept") is not None:
                msg = mgr.append_bound_memory(aid, wd, content, section, kw["concept"], str(kw.get("base") or ""))
                return ToolResult(True, content=msg)
            if mode in ("update", "patch") and hasattr(mgr, "adapt_memory_edit"):
                msg = mgr.adapt_memory_edit(aid, wd, scope, mode, kw)
                if msg:
                    return ToolResult(True, content=msg)
            if scope == "global" and mode in ("update", "merge", "plan"):
                if mode == "update":
                    r = mgr.update_memory_entry(
                        aid,
                        str(kw.get("id") or ""),
                        content,
                        section,
                        source={"kind": "conversation"},
                    )
                elif mode == "merge":
                    r = mgr.merge_memory_entries(
                        aid,
                        [str(x) for x in kw.get("ids") or []],
                        content,
                        section,
                    )
                else:
                    r = mgr.apply_memory_plan(aid, kw.get("plan") or [], str(kw.get("reason") or ""))
                if not r.get("ok"):
                    return ToolResult(False, error=str(r.get("error") or "写入失败"))
                return ToolResult(True, content=str(r["message"]))
            if scope == "global" and mode == "delete" and str(kw.get("id") or "").strip():
                r = mgr.delete_memory_entry_by_id(aid, str(kw["id"]), str(kw.get("reason") or ""))
                if not r.get("ok"):
                    return ToolResult(False, error=f"删除失败：{r.get('error')}")
                return ToolResult(True, content=f"已软删 {kw['id']}（历史版本保留，可回滚）。")
            if mode == "delete":
                del_section = str(kw.get("section") or "").strip()
                if scope != "global" or not del_section:
                    return ToolResult(False, error="delete 只支持 scope=global 且必须带 section")
                del_index = int(kw.get("index") or 0)
                r = mgr.delete_memory_entry(aid, del_section, del_index)
                if not r.get("ok"):
                    return ToolResult(
                        False,
                        error=(
                            f"删除失败：{r.get('error')}（「{del_section}」共 {r.get('count', 0)} 条，index 从 1 起）。"
                            "先 memory_read(scope=global) 确认序号，或改用 id 删。"
                        ),
                    )
                return ToolResult(
                    True,
                    content=f"已删除「{del_section}」第 {del_index} 条（{r.get('id')}）：{r.get('removed')}。",
                )
            # 全局记忆分区：schema 非空时强制归属（空 = 自由格式，全部跳过）
            dry_run = bool(kw.get("dry_run"))
            base = str(kw.get("base") or "").strip()
            if dry_run:
                current_base = mgr.memory_fingerprint(aid, "global")
                if base and base != current_base:
                    return ToolResult(False, error="版本冲突：请先 memory_read(scope=global)，基于最新版本重新 dry_run。")
                base = current_base
            sections = mgr.memory_sections(aid) if scope == "global" else []
            counts = "自由格式"
            if sections:
                names = [str(s.get("name") or "") for s in sections]
                if mode == "append":
                    if not section:
                        return ToolResult(
                            False,
                            error=(
                                "追加被拒绝：全局记忆已定义分区，append 必须带 section。"
                                f"可用分区：{'、'.join(names)}。"
                                "按内容性质选最匹配的一个；归属不了的条目不要写。"
                            ),
                        )
                    if section not in names:
                        return ToolResult(
                            False,
                            error=(
                                f"追加被拒绝：分区「{section}」不在清单内。"
                                f"可用分区：{'、'.join(names)}。"
                                "禁自建分区，选一个最匹配的；都没有合适的就别写这条。"
                            ),
                        )
                else:
                    v = mgr.validate_global_memory(aid, content)
                    if not v.get("ok"):
                        return ToolResult(
                            False,
                            error=_section_diag_text(v, mode="replace"),
                        )
                    counts = _counts_text(v)
            if mode == "append":
                # 当前 manager 在同一把锁内去重、校验限额、提交。旧版保留工具层预检。
                if not hasattr(mgr, "replace_global_memory"):
                    if scope == "global":
                        new_total = int(mgr.memory_usage_chars(aid)["global"]) + len(content) + 12
                    else:
                        cur = str(mgr.read_project_memory(aid, wd) or "").strip()
                        new_total = len(cur) + len(content) + int(bool(cur))
                    if new_total > lim:
                        return ToolResult(False, error=_over_quota_hint(mgr, aid, scope, section, new_total - lim, lim))
                r = _retry(lambda: mgr.append_memory(aid, scope, content, workdir=wd, section=section))
                if r.get("over"):
                    return ToolResult(False, error=_over_quota_hint(mgr, aid, scope, section, r["over"], lim))
                if not r.get("ok"):
                    return ToolResult(False, error=f"追加失败: {r.get('error')}")
                ref = f" [{r['id']}]" if r.get("id") else ""
                if r.get("duplicate"):
                    return ToolResult(True, content=f"{label}记忆已有相同内容{ref}，未重复写入。")
                where = f"「{section}」分区" if section else ""
                if scope == "project" and hasattr(mgr, "_core_recall"):
                    rows = mgr._core_recall().project_records(mgr.read_project_memory(aid, wd).strip())
                    refs = [row.ref for row in rows if row.text == content.removeprefix("- ")]
                    if len(refs) == 1:
                        ref = f" [{refs[0]}]（仅写入正文，若取代旧日志请读 project 后用 bind 和 concept.supersedes）"
                note = ""
                if len(content) > _ENTRY_HINT_CHARS:
                    note = (
                        f"\n（提醒：这条 {len(content)} 字偏长，碎片化记忆建议 ≤{_ENTRY_HINT_CHARS} 字，"
                        "下次可拆成两条）"
                    )
                return ToolResult(
                    True,
                    content=f"已追加到{label}记忆{where}{ref}（现 {r.get('chars')} 字）。已有内容不受影响。{note}",
                )
            # ── 整体替换：超限预检 → 乐观锁 + 收缩确认 → 锁内快照落盘 ──
            projected = len(content)
            if scope == "global" and hasattr(mgr, "preview_replace_chars"):
                projected = int(mgr.preview_replace_chars(aid, content))
            if projected > lim:
                # 按区统计超出量，把「删哪条」说具体（整篇重写对模型是不可控动作）
                first_sec = ""
                try:
                    heavy = [
                        (n, int(sum(e["chars"] for e in mgr.memory_section_entries(aid, n))))
                        for n in [str(s.get("name") or "") for s in mgr.memory_sections(aid)]
                        if n
                    ]
                    if heavy:
                        first_sec = max(heavy, key=lambda x: x[1])[0]
                except Exception:
                    first_sec = ""
                return ToolResult(
                    False,
                    error=_over_quota_hint(
                        mgr, aid, scope, first_sec, projected - lim, lim
                    ),
                )
            if dry_run:
                impact = ""
                if hasattr(mgr, "preview_global_memory_replace"):
                    review = mgr.preview_global_memory_replace(aid, content, base)
                    if not review.get("ok"):
                        if review.get("error") == "conflict":
                            return ToolResult(False, error="版本冲突：请基于最新版本重新 dry_run。")
                        return ToolResult(False, error=f"预览失败：{review.get('error')}")
                    impact = f"预计新增 {review['added']} 条、修改 {review['updated']} 条、删除 {review['deleted']} 条。"
                return ToolResult(
                    True, content=f"校验通过（dry_run，未写入记忆）。{counts}，预计 {projected}/{lim} 字。{impact}"
                )
            consolidate = bool(kw.get("consolidate"))
            if scope == "global" and hasattr(mgr, "replace_global_memory"):
                r = _retry(
                    lambda: mgr.replace_global_memory(
                        aid, content, confirm=bool(kw.get("confirm")), base=base, require_base=True
                    )
                )
                if not r.get("ok") and r.get("error") == "confirm_required":
                    return ToolResult(
                        False,
                        error=(
                            f"这次替换会删除 {len(r.get('removed') or [])} 条"
                            f"（保留 {r.get('kept')}、新增 {r.get('added')}）。"
                            "确认要删就带 confirm=true 重试；只想补充内容请改用 mode=append。"
                        ),
                    )
            elif scope == "global":
                # 热重载窗口期可能拿到旧 manager（无 v2 方法）：回退旧写路径，不硬失败
                r = _retry(
                    lambda: mgr.write_memory_guarded(
                        aid,
                        "global",
                        content,
                        base=base,
                        consolidate=consolidate,
                        snapshot=lambda: mgr.snapshot_memory(aid, "global"),
                    )
                )
            else:
                r = _retry(
                    lambda: mgr.write_memory_guarded(
                        aid,
                        "project",
                        content,
                        base=base,
                        consolidate=consolidate,
                        snapshot=lambda: mgr.snapshot_memory(aid, "project", wd),
                        workdir=wd,
                        **({"before": str(kw["before"])} if mode == "patch" else {}),
                    )
                )
            if not r.get("ok", False):
                err = str(r.get("error"))
                if err == "conflict":
                    return ToolResult(
                        False,
                        error=(
                            f"版本冲突：{label}记忆已被其他会话修改（当前 base: {r.get('cur_base')}）。"
                            f"先 memory_read(scope={scope}) 读最新全文（返回末尾带新 base），"
                            "基于新版本重做修改后带新 base 再写。"
                        ),
                    )
                if err == "shrink":
                    return ToolResult(
                        False,
                        error=(
                            f"写入被拒绝：新内容 {r.get('new_chars')} 字符比现有 {r.get('old_chars')} 字符缩水超 60%。"
                            "若是有意整理（合并/删过时条目）带 consolidate=true 重试；"
                            "若只是想记一条，改用 mode=append。"
                        ),
                    )
                if err == "unreadable":
                    return ToolResult(
                        False,
                        error=(
                            f"{label}记忆文件此刻不可读（可能被网盘同步、杀毒扫描或其他程序占用）。"
                            "为防误覆盖已拒绝写入，请稍后重试；反复出现请检查文件占用状态。"
                        ),
                    )
                return ToolResult(False, error=f"写记忆失败: {err}")
            return ToolResult(True, content=f"已更新{label}记忆 MEMORY.md（{r.get('chars')} 字）。")

        if scope == "daily":
            if not wd:
                return ToolResult(True, content="当前没有设置工作目录，无法写工作日志。")
            # 按门禁给出的批次核对，已读页与当前文件版本不一致时保留待整理状态。
            if kw.get("mark_distilled"):
                if content:
                    return ToolResult(False, error="打标和追加请分开调用，防止遗漏本次日志。")
                try:
                    dates = mgr.undistilled_daily_before(aid, wd)
                except Exception as e:
                    return ToolResult(False, error=f"查询未蒸馏日志失败: {e}")
                if not dates:
                    return ToolResult(True, content="当前没有未打标日志。")
                done, merged_total, failures = [], 0, []
                options = _review_args(mgr, tool_ctx)
                batch = dates[: mgr.distill_batch_size()] if options else dates
                for d in batch:
                    r = _retry(lambda d=d: mgr.mark_daily_distilled(aid, wd, d, **options))
                    if not r.get("ok"):
                        failures.append(f"{d}: {r.get('error')}")
                        continue
                    done.append(d)
                    merged_total += int(r.get("merged") or 0)
                if failures and not done:
                    return ToolResult(False, error="打标失败: " + "; ".join(failures))
                msg = f"已给 {len(done)} 天日志打蒸馏标（{', '.join(done)}，保留可查）。"
                if merged_total:
                    msg += f" 归档后又有追加的残留条目 {merged_total} 条已并入归档。"
                if len(dates) > len(batch):
                    msg += f" 还有 {len(dates) - len(batch)} 天，重试写入以获取下一批清单。"
                if failures:
                    msg += " 失败: " + "; ".join(failures)
                return ToolResult(True, content=msg)
            # 新日门禁：今天还没写过、且存在未蒸馏旧日志 → 拒绝并返回蒸馏指令
            today = datetime.now().strftime("%Y-%m-%d")
            if not mgr.daily_exists(aid, wd, today):
                try:
                    gate = mgr.distill_gate_block(aid, wd)
                except Exception:
                    gate = ""  # 门禁查询异常不阻断正常写入
                if gate:
                    return ToolResult(False, error=gate)
            # 追加恒写系统当日日志：日期由时钟决定（date 参数已从工具面移除）
            r = _retry(
                lambda: mgr.append_daily(
                    aid, wd, content, "", str(kw.get("level") or "INFO"), str(kw.get("summary") or "")
                )
            )
            if not r.get("ok"):
                if r.get("error") == "too_long":
                    lim = r.get("limit") or 400
                    return ToolResult(
                        False,
                        error=(
                            f"写入被拒绝：日志正文 {r.get('chars')}/{lim} 字符超上限。"
                            "日志是索引不是报告：只写结论、关键数字、坑与修法；过程叙述、复述需求、"
                            "推理过程全砍。超长内容改写项目 MEMORY.md 或留在会话里。压缩后重试。"
                        ),
                    )
                return ToolResult(False, error=f"写日志失败: {r.get('error')}")
            if r.get("duplicate"):
                return ToolResult(True, content=f"{r['date']} 已记录相同执行结果，未重复追加。")
            return ToolResult(True, content=f"已追加到 {r.get('date')} 工作日志（现 {r.get('chars')} 字）。")

        return ToolResult(False, error="scope 必须是 global / project / daily 之一")
    except Exception as e:
        return ToolResult(False, error=f"写入记忆失败: {e}")


# 注：写入后**不**失效会话 system prompt 缓存（用户决策 2026-10-13）。
# 已有会话的历史消息本就不会因记忆变化而更新，中途重建 system prompt 只会
# 造成前缀抖动（浪费 API prompt cache），且刚写完的记忆模型自己最清楚。
# 新记忆的可见路径：① 本会话随时 memory_read 读取；② 新会话/清空/压缩时
# 自然重建注入；③ UI「查看」直读磁盘。记忆开关/人格等结构性变更仍走失效
# （见 assistant_card 的开关处理，那类变更各会话必须重新构建身份块）。


_READ_SCHEMA = {
    "type": "function",
    "function": {
        "name": "memory_read",
        "description": (
            "查旧决策或历史先用 scope=recall + search 跨三层检索，有来源可回查。默认概览，global/project 读长期记忆，daily 查日志，写全局前读 sections。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "scope": {
                    "type": "string",
                    "description": "recall/global/project/daily/sections/ontology（实体关系）/quality（记忆质量和冲突）",
                },
                "id": {"type": "string", "description": "global 条目全文"},
                "version": {"type": "string", "description": "recall 明确指定适用版本，例如 v2.1"},
                "date": {
                    "type": "string",
                    "description": "daily 日期 YYYY-MM-DD，与日期范围互斥；缺省列近期",
                },
                "page": {
                    "type": "integer",
                    "description": "长文档或日志页码，默认 1，日志每页 20 条",
                },
                "level": {
                    "type": "string",
                    "description": "等级，逗号分隔",
                },
                "from_date": {
                    "type": "string",
                    "description": "起日 YYYY-MM-DD（含）",
                },
                "to_date": {
                    "type": "string",
                    "description": "止日 YYYY-MM-DD（含）",
                },
                "search": {
                    "type": "string",
                    "description": "recall 用中文主题或标识符；daily 支持忽略大小写正则，无效按子串",
                },
                "summary_only": {
                    "type": "boolean",
                    "description": "仅时刻、等级、摘要",
                },
                "limit": {
                    "type": "integer",
                    "description": "recall 默认 6 条，最多 12；日志索引默认 7 天，最多 90",
                },
            },
        },
    },
}

_WRITE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "memory_write",
        "description": (
            "项目追加可同时传 concept 绑定本体，取代旧日志需 concept.supersedes。写长期记忆，每行一条结论，不记过程。daily=追加跨会话有用的定案、坑与修法、基线或明确要求，同任务只记最终结果一次；遇蒸馏提示先整理打标。project=仅记 AGENTS.md 未覆盖的项目经验。global=仅存用户明确的跨项目规则或通用经验，禁存密钥；超限先清旧条目。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "scope": {
                    "type": "string",
                    "description": "daily/project/global；只有按预览 id 确认时省略 scope",
                },
                "content": {
                    "type": "string",
                    "description": "daily ≤400 字；其余单条或 replace 全文，global 按 ## 分区",
                },
                "mode": {
                    "type": "string",
                    "description": (
                        "project/global：append（默认）或 replace；project 可用 patch 修改一处；global 另有 "
                        "update/delete（软删）/merge/plan。global/project 用 bind 或 unbind 管理实体，需 id 和 base。"
                        "用户明确纠正时用 correct，需 id、base=last_read、content（纯正文，无标题、ID 或列表符）。反馈本轮召回用 feedback，需 id、outcome"
                    ),
                },
                "outcome": {
                    "type": "string",
                    "enum": ["used", "failed", "irrelevant"],
                    "description": "实际采用、使用失败或误召回，模型不能自报验证成功",
                },
                "value": {"type": "string", "description": "correct 所更正的属性值，必须在新正文中"},
                "concept": {
                    "type": "object",
                    "description": "project append 可同时绑定实体，已有条目用 bind。evidence 和 supersedes 仅项目可用，引用日期#当日序号。",
                    "properties": {
                        "name": {"type": "string"},
                        "kind": {
                            "type": "string",
                            "enum": ["component", "tool", "decision", "constraint", "preference"],
                        },
                        "valid_from": {"type": "string", "description": "生效首日 YYYY-MM-DD"},
                        "valid_until": {"type": "string", "description": "生效末日 YYYY-MM-DD"},
                        "version": {"type": "string", "description": "仅适用指定版本"},
                        "subject": {"type": "string", "description": "需检测冲突的属性名，配合 value"},
                        "value": {"type": "string", "description": "该属性在正文中的取值"},
                        "cause": {"type": "string", "description": "原因实体名称，同一范围"},
                        "fix": {"type": "string", "description": "修复实体名称，同一范围"},
                        "verify": {"type": "string", "description": "验证实体名称，同一范围"},
                        "aliases": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选，只有不同称呼时才传",
                        },
                        "evidence": {
                            "type": "array",
                            "description": "支持结论的执行日志，只填 YYYY-MM-DD#1 这样的标识，无则省略",
                            "items": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}#[1-9]\d{0,7}$"},
                        },
                        "supersedes": {
                            "type": "array",
                            "description": "已被推翻的旧日志，只填 YYYY-MM-DD#1 这样的标识，无则省略",
                            "items": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}#[1-9]\d{0,7}$"},
                        },
                    },
                    "required": ["name", "kind"],
                },
                "before": {"type": "string", "description": "project patch 唯一原文，content 为替代文本，须带 base"},
                "index": {
                    "type": "integer",
                    "description": "global 删除：分区内序号，从 1 起，可替代 id",
                },
                "section": {
                    "type": "string",
                    "description": "global 追加/按序号删用已有分区名，project 追加可指定二级标题",
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "首次传 global replace 正文创建草稿，成功或失败均返回 id 和可编辑文件路径。编辑后只传 id 和 dry_run=true 复检。",
                },
                "base": {
                    "type": "string",
                    "description": "替换传上次的 base。correct/bind/unbind 先读当前层，base 可直接填 last_read",
                },
                "consolidate": {
                    "type": "boolean",
                    "description": "替换缩水超 60% 必须 true",
                },
                "level": {
                    "type": "string",
                    "description": "daily：INFO（默认）/WARNING/ERROR",
                },
                "summary": {
                    "type": "string",
                    "description": "daily 结论，≤30 字",
                },
                "mark_distilled": {
                    "type": "boolean",
                    "description": "daily 标记已整理的旧日志，保留原文，省略 content",
                },
                "id": {
                    "type": "string",
                    "description": "复检传草稿 id 和 dry_run=true；预检通过后只传草稿 id 提交。其余操作用条目 ID、项目 L行号或日志 YYYY-MM-DD#序号。",
                },
                "ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "global 合并，至少两个 ID",
                },
                "reason": {
                    "type": "string",
                    "description": "删除、合并或补丁原因",
                },
                "confirm": {
                    "type": "boolean",
                    "description": "一次删超 30% 活跃条目须 true",
                },
                "plan": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "global 批量 update/delete/move/pin；各带 id 及 content/无/section/pinned",
                },
            },
        },
    },
}


def _validate_v2_args(kw) -> str:
    mode = str(kw.get("mode") or "").strip().lower()
    if mode == "update" and not str(kw.get("id") or "").strip():
        return "update 需要 id"
    if mode == "delete" and not str(kw.get("id") or "").strip():
        if not (str(kw.get("section") or "").strip() and kw.get("index")):
            return "delete 需要 id（或 section + index 双参数）"
    if mode == "merge" and (not isinstance(kw.get("ids"), list) or len(kw["ids"]) < 2):
        return "merge 需要至少两个 ids"
    if mode == "plan" and not isinstance(kw.get("plan"), list):
        return "plan 需要 plan 数组"
    return ""


def register(registry):
    """工具插件化注册入口（PluginToolLoader 调用）"""
    registry.register(
        "memory_read",
        _READ_SCHEMA,
        impl=_read_impl,
        danger="safe",
        icon="experience",
        cn_name="读取记忆",
        group=_GROUP,
        description="读取助手长期记忆（全局/项目/日志）",
        aliases=["读记忆", "查看记忆"],
        metadata={"discovery_intent": "memory_read"},
    )
    registry.register(
        "memory_write",
        _WRITE_SCHEMA,
        impl=_write_impl,
        danger="safe",
        icon="experience",
        cn_name="写入记忆",
        group=_GROUP,
        description="写入助手长期记忆（日志追加/项目笔记/全局记忆）",
        aliases=["写记忆", "记笔记"],
        metadata={"discovery_intent": "memory_write"},
    )
