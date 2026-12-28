# -*- coding: utf-8 -*-
"""welcome_panel.py — 欢迎卡片「助手」tab 的面板渲染。

布局：顶部是当前助手、切换入口和对话操作；下方是记忆、经验摘要和管理入口。

两条口径：
1. **开关只管注入**：memory_enabled / experience_enabled 关闭时预览照常渲染，
   仅在状态行标注「已关闭 · 不注入对话」，不置灰、不隐藏、不影响整理。
2. **选中态按窗口隔离**：欢迎卡片每窗口一张，选中助手存 ``_selected``
   （window_id → aid）；点击后由调用方广播 EV_WELCOME_TAB_REFRESHED 重渲。

数据源全部走 AssistantManager 公开方法；记忆只 replay 一次 state，
用量与分区字符合成都基于同一份 state，避免重复读事件文件。
"""

from __future__ import annotations

import base64
import mimetypes
import re
import time
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger

# ── 欢迎卡片动作（data-type）──────────────────────────────────
ACTION_INSERT = "assistant-hub-insert"
ACTION_SELECT = "assistant-hub-select"
ACTION_TOGGLE = "assistant-hub-toggle"
ACTION_ORGANIZE = "assistant-hub-organize"
ACTION_OPEN = "assistant-hub-open"
ACTION_TAB = "assistant-hub-tab"
ACTION_NEW = "assistant-hub-new"
ACTION_PRIMARY = "assistant-hub-primary"

_PREVIEW_ROWS = 2      # 全局 / 项目各预览两条，详情从「全部记忆」进入
_LOG_DAYS = 2
_LOG_ROWS = 1          # 每天预览一条
_EXP_ROWS = 2          # 预览两个经验分类

#: 各窗口当前选中的助手（window_id → aid）
_selected: Dict[str, str] = {}

#: 各窗口记忆面板当前分段（window_id → global/project/daily）
_tabs: Dict[str, str] = {}

#: 刚被点击切换的开关：{(window_id, aid, kind): 时间戳}
#: 开关状态变更后整块 HTML 会被重渲，新 DOM 没有「旧值」可过渡，CSS transition
#: 永远不会播放（用户看到的开关是直接跳过去的）。渲染时据此给该开关打一次性
#: animation 类，用 keyframes 补出滑动过程；过期条目在读取时顺手清理。
_toggled: Dict[tuple, float] = {}
_TOGGLE_ANIM_TTL = 0.9

def mark_toggle(window_id: str, aid: str, kind: str) -> None:
    """记录一次用户点击切换（供下次渲染播放开关动画）。"""
    _toggled[(str(window_id or ""), str(aid or ""), str(kind or ""))] = time.monotonic()
    if len(_toggled) > 32:
        now = time.monotonic()
        for k in [k for k, t in _toggled.items() if now - t > _TOGGLE_ANIM_TTL]:
            _toggled.pop(k, None)

def _take_toggle_anim(window_id: str, aid: str, kind: str) -> bool:
    """取出并消费一次开关动画标记（超过 TTL 视为失效，不播放）。"""
    key = (str(window_id or ""), str(aid or ""), str(kind or ""))
    stamp = _toggled.pop(key, None)
    return stamp is not None and (time.monotonic() - stamp) <= _TOGGLE_ANIM_TTL

_TAB_IDS = {"global": "ah2-mg", "project": "ah2-mp", "daily": "ah2-md"}

#: 头像 data-URI 缓存：{(path, mtime): data_uri}
_avatar_uri_cache: Dict[str, str] = {}


def remember_selection(window_id: str, aid: str) -> None:
    """记录某窗口的选中助手（空 aid 清除）。"""
    if not window_id:
        return
    if aid:
        _selected[window_id] = aid
    else:
        _selected.pop(window_id, None)


def selected_aid(window_id: str) -> str:
    return _selected.get(window_id, "")


def remember_tab(window_id: str, tab: str) -> None:
    """记录记忆面板分段；重渲后保持用户停留的那一段。"""
    if window_id and tab in _TAB_IDS:
        _tabs[window_id] = tab


def selected_tab(window_id: str) -> str:
    return _tabs.get(window_id, "global")


#: 迁移后的记忆正文会带 ``[m8e9qnm]`` 前缀（id 已单独渲染），展示前剥掉
_LEADING_ID = re.compile(r"^\[[A-Za-z0-9_\-]{3,16}\]\s*")


def _clean_text(text: str) -> str:
    return _LEADING_ID.sub("", (text or "").strip())


def _exp_preview(preview: str, limit: int = 28) -> str:
    """经验预览只留首条（存储层用「；」串了前三条），过长截断。"""
    first = (preview or "").split("；")[0].strip()
    return first if len(first) <= limit else first[: limit - 1] + "…"


def _fmt_chars(n: int) -> str:
    try:
        return f"{int(n):,}"
    except Exception:
        return str(n)


def _avatar_data_uri(aid: str, mgr) -> str:
    """助手头像 → base64 data URI（mtime 入键，头像更换自动失效）"""
    try:
        p = mgr.assistant_avatar_path(aid)
        if not p:
            return ""
        key = f"{p}:{int(p.stat().st_mtime)}"
        cached = _avatar_uri_cache.get(key)
        if cached:
            return cached
        mime = mimetypes.guess_type(str(p))[0] or "image/png"
        uri = f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode('ascii')}"
        if len(_avatar_uri_cache) > 64:
            _avatar_uri_cache.clear()
        _avatar_uri_cache[key] = uri
        return uri
    except Exception:
        return ""


def _project_rows(text: str, limit: int) -> List[Dict[str, str]]:
    """项目记忆正文 → [{section, text}]（``## 分区`` + ``- 条目``）。"""
    rows: List[Dict[str, str]] = []
    section = ""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if not line.startswith(("- ", "* ")):
            continue
        body = line[2:].strip()
        if not body:
            continue
        rows.append({"section": section, "text": _clean_text(body)})
        if len(rows) >= limit:
            break
    return rows


def _daily_rows(mgr, aid: str, workdir: str, date: str) -> List[Dict[str, str]]:
    """单日日志 → [{time, level, summary}]；解析不了的行直接跳过。"""
    out: List[Dict[str, str]] = []
    try:
        text = mgr.read_daily(aid, workdir, date) or ""
    except Exception:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2:
            continue
        stamp = parts[0]
        tm = stamp.split(" ")[-1][:5] if " " in stamp else stamp[:5]
        summary = parts[2] if len(parts) > 2 and parts[2] else (parts[-1][:60] if len(parts) > 2 else "")
        out.append({"time": tm, "level": parts[1] or "INFO", "summary": summary})
    return out


def _collect(mgr, a, workdir: str, project_name: str) -> Dict[str, Any]:
    """一个助手的预览快照（字段齐备，渲染层不再 try）。"""
    d: Dict[str, Any] = {
        "global": {"used": 0, "limit": 0, "sections": [], "recent": [], "total": 0},
        "project": {"used": 0, "limit": 0, "rows": [], "name": project_name, "has_workdir": bool(workdir)},
        "daily": {"today": 0, "total": 0, "undistilled": 0, "days": [], "has_workdir": bool(workdir)},
        "exp": {"total": 0, "cats": [], "cat_count": 0},
    }
    try:
        lim = mgr.memory_max_chars(a.id)
        d["global"]["limit"] = int(lim.get("global") or 0)
        d["project"]["limit"] = int(lim.get("project") or 0)
    except Exception as e:
        logger.debug(f"[assistant_hub] 欢迎卡片记忆上限读取失败 ({a.id}): {e}")

    # 全局记忆：replay 一次，用量 / 分区字符 / 条目全复用
    try:
        state = mgr.memory_state(a.id)
        view = mgr._core_view()
        d["global"]["used"] = int(view.state_cost(state) or 0)
        sec_chars = view.section_costs(state) or {}
        sections = mgr.memory_sections(a.id) or []
        tone_by = {
            str(s.get("name") or ""): ("emotional" if str(s.get("tone") or "") == "emotional" else "rational")
            for s in sections
        }
        counts: Dict[str, int] = {}
        recent: List[Dict[str, Any]] = []
        for eid, item in (state.get("entries") or {}).items():
            if item.get("state") != "active":
                continue
            act = item.get("active") or {}
            sec = str(act.get("section") or "")
            counts[sec] = counts.get(sec, 0) + 1
            text = _clean_text(str(act.get("text") or ""))
            if not text:
                continue
            recent.append(
                {
                    "id": eid,
                    "text": text,
                    "tone": tone_by.get(sec, "rational"),
                    "created": str(act.get("created_at") or ""),
                    "pinned": bool(act.get("pinned")),
                }
            )
        d["global"]["sections"] = [
            {
                "name": str(s.get("name") or ""),
                "tone": tone_by.get(str(s.get("name") or ""), "rational"),
                "chars": int(sec_chars.get(str(s.get("name") or "")) or 0),
                "count": int(counts.get(str(s.get("name") or ""), 0)),
            }
            for s in sections
        ]
        # 置顶在前，其余按写入时间新→旧（两次稳定排序）
        recent.sort(key=lambda x: x["created"], reverse=True)
        recent.sort(key=lambda x: not x["pinned"])
        d["global"]["recent"] = recent[:_PREVIEW_ROWS]
        d["global"]["total"] = sum(counts.values())
    except Exception as e:
        logger.debug(f"[assistant_hub] 欢迎卡片全局记忆快照失败 ({a.id}): {e}")

    # 项目记忆
    if workdir:
        try:
            p_text = mgr.read_project_memory(a.id, workdir) or ""
            d["project"]["used"] = len(p_text.strip())
            d["project"]["rows"] = _project_rows(p_text, _PREVIEW_ROWS)
        except Exception as e:
            logger.debug(f"[assistant_hub] 欢迎卡片项目记忆快照失败 ({a.id}): {e}")

        # 项目日志：最近 N 天，每天最多 M 条
        try:
            days = mgr.list_daily(a.id, workdir, limit=_LOG_DAYS) or []
            today = datetime.now().strftime("%Y-%m-%d")
            out_days = []
            total = 0
            undistilled = 0
            for day in days:
                date = str(day.get("date") or "")
                rows = _daily_rows(mgr, a.id, workdir, date)
                total += len(rows)
                if not day.get("distilled"):
                    undistilled += 1
                out_days.append(
                    {
                        "date": date,
                        "today": date == today,
                        "distilled": bool(day.get("distilled")),
                        "rows": rows[:_LOG_ROWS],
                    }
                )
            d["daily"] = {
                "today": len(out_days[0]["rows"]) if out_days and out_days[0]["today"] else 0,
                "total": total,
                "undistilled": undistilled,
                "days": out_days,
                "has_workdir": True,
            }
        except Exception as e:
            logger.debug(f"[assistant_hub] 欢迎卡片日志快照失败 ({a.id}): {e}")

    # 经验
    try:
        cats = mgr.experience_list(a.id) or []
        cats.sort(key=lambda c: -int(c.get("count") or 0))
        d["exp"]["total"] = sum(int(c.get("count") or 0) for c in cats)
        d["exp"]["cat_count"] = len(cats)
        d["exp"]["cats"] = cats[:_EXP_ROWS]
    except Exception as e:
        logger.debug(f"[assistant_hub] 欢迎卡片经验快照失败 ({a.id}): {e}")

    return d


# ── 渲染片段 ──────────────────────────────────────────────────


def _stat_common(used: int, limit: int) -> str:
    over = used - limit if limit and used > limit else 0
    head = f"<b>{_fmt_chars(used)} / {_fmt_chars(limit)} 字</b>" if limit else f"<b>{_fmt_chars(used)} 字</b>"
    return head


def _sw_html(on: bool, aid: str, kind: str, anim: bool = False) -> str:
    state = "on" if on else "off"
    tip = "已启用：注入对话" if on else "已关闭：不注入对话（预览照常）"
    # 不用 title：WebEngine 的原生 title tooltip 由 Chromium 绘制，标题栏主题
    # 管不到它（浅色主题下仍是黑底），统一改自绘 data-tip。
    return (
        f'<button type="button" class="ah2-sw {state}{" anim" if anim else ""} context-tag" '
        f'id="ah2-switch-{kind}" data-welcome-focus="ah2-switch-{kind}" '
        f'data-type="{ACTION_TOGGLE}" data-content="{escape(aid)}|{kind}" '
        f'data-tip="{escape(tip)}" role="switch" aria-label="{"记忆" if kind == "memory" else "经验"}注入" '
        f'aria-checked="{"true" if on else "false"}"></button>'
    )


def _off_note(on: bool) -> str:
    return "" if on else '<span class="ah2-off-inline">已关闭 · 不注入对话</span>'


def _render_memory_pane(d: Dict[str, Any], aid: str, on: bool, tab: str, sw_anim: bool = False) -> str:
    g = d["global"]
    used, limit = int(g["used"]), int(g["limit"])
    over = used - limit if limit and used > limit else 0
    pct = 100.0 if not limit else min(100.0, used * 100.0 / limit)
    meter_cls = "over" if over else ""

    parts = [f'{escape(s["name"])} {int(s["count"])}' for s in g["sections"] if s["name"]]
    chips = f'<div class="ah2-seclist">{escape(" · ".join(parts))}</div>' if parts else '<div class="ah2-empty">暂无分区</div>'

    if g["recent"]:
        rows = "".join(
            f'<div class="ah2-it"><i class="ah2-dot {e["tone"]}"></i>'
            f'<span class="ah2-tx">{escape(e["text"])}</span>'
            f'<span class="ah2-id">{escape(e["id"])}</span></div>'
            for e in g["recent"]
        )
        rows = f'<div class="ah2-lst">{rows}</div>'
    else:
        rows = '<div class="ah2-empty">暂无记忆条目</div>'

    if over:
        stat_tail = f'<span class="ah2-warn">超上限 {_fmt_chars(over)}，建议整理</span>'
    else:
        stat_tail = f'<span>共 {_fmt_chars(g["total"])} 条 · 剩 {_fmt_chars(max(0, limit - used))} 字</span>'
    pg = (
        f'<div class="ah2-pane ah2-pg">'
        f'<div class="ah2-stat">{_stat_common(used, limit)}{stat_tail}{_off_note(on)}</div>'
        f'<div class="ah2-meter"><i class="{meter_cls}" style="width:{pct:.1f}%"></i></div>'
        f"{chips}{rows}</div>"
    )

    p = d["project"]
    if not p["has_workdir"]:
        pp = (
            '<div class="ah2-pane ah2-pp">'
            '<div class="ah2-stat"><b>未选择项目</b><span>切到具体项目后查看项目记忆</span></div>'
            "</div>"
        )
    else:
        p_used, p_limit = int(p["used"]), int(p["limit"])
        p_over = p_used - p_limit if p_limit and p_used > p_limit else 0
        p_pct = 100.0 if not p_limit else min(100.0, p_used * 100.0 / p_limit)
        rows = "".join(
            f'<div class="ah2-it"><i class="ah2-dot rational"></i>'
            f'<span class="ah2-tx">{escape(r["text"])}</span></div>'
            for r in p["rows"]
        )
        if not rows:
            rows = '<div class="ah2-empty">暂无项目记忆，可在助手中心写入</div>'
        pp = (
            f'<div class="ah2-pane ah2-pp">'
            f'<div class="ah2-stat">{_stat_common(p_used, p_limit)}'
            f'<span>{escape(str(p["name"] or "当前项目"))}</span>{_off_note(on)}</div>'
            f'<div class="ah2-meter"><i class="{"over" if p_over else ""}" style="width:{p_pct:.1f}%"></i></div>'
            f'<div class="ah2-lst">{rows}</div></div>'
        )

    dl = d["daily"]
    if not dl["has_workdir"]:
        pd = (
            '<div class="ah2-pane ah2-pd">'
            '<div class="ah2-stat"><b>未选择项目</b><span>切到具体项目后查看项目日志</span></div>'
            "</div>"
        )
    else:
        day_blocks = []
        for day in dl["days"]:
            label = f'{day["date"][5:]} · 今天' if day["today"] else day["date"][5:]
            if day["distilled"]:
                label += " · 已蒸馏"
            rows = "".join(
                f'<div class="ah2-it ah2-it-log"><span class="ah2-tm">{escape(r["time"])}</span>'
                f'<span class="ah2-tx">{escape(r["summary"])}</span></div>'
                for r in day["rows"]
            )
            if not rows:
                continue
            day_blocks.append(f'<div class="ah2-day">{escape(label)}</div>{rows}')
        if day_blocks:
            body = "".join(day_blocks)
        else:
            body = '<div class="ah2-empty">近两天没有日志</div>'
        pd = (
            f'<div class="ah2-pane ah2-pd">'
            f'<div class="ah2-stat"><b>今日 {_fmt_chars(dl["today"])} 条</b>'
            f'<span>近 {len(dl["days"])} 天 {_fmt_chars(dl["total"])} 条 · 未蒸馏 {dl["undistilled"]} 天</span>'
            f"{_off_note(on)}</div>"
            f'<div class="ah2-lst">{body}</div></div>'
        )

    tabs = "".join(
        f'<button type="button" class="ah2-tb context-tag" id="{_TAB_IDS[key]}" '
        f'data-welcome-focus="{_TAB_IDS[key]}" aria-pressed="{str(tab == key).lower()}" '
        f'data-type="{ACTION_TAB}" data-content="{key}">{label}</button>'
        for key, label in (("global", "全局"), ("project", "项目"), ("daily", "日志"))
    )
    preview = {"global": pg, "project": pp, "daily": pd}[tab]
    return (
        '<section class="ah2-pn">'
        '<div class="ah2-ph"><span class="ah2-pt">记忆</span>'
        f"{_sw_html(on, aid, 'memory', sw_anim)}</div>"
        f'<div class="ah2-seg" role="group" aria-label="记忆范围">{tabs}</div>'
        f"{preview}"
        '<div class="ah2-pf">'
        f'{_button("整理记忆", ACTION_ORGANIZE, aid + "|memory", tip="生成整理提示词填入输入框，不自动发送")}'
        f'{_button("全部记忆 ›", ACTION_OPEN, aid + "|memory", cls="ah2-b ah2-link")}'
        "</div></section>"
    )


def _render_experience_pane(d: Dict[str, Any], aid: str, on: bool, sw_anim: bool = False) -> str:
    e = d["exp"]
    if e["cats"]:
        rows = "".join(
            f'<div class="ah2-cat"><span class="ah2-cn">{escape(str(c.get("category") or ""))}</span>'
            f'<span class="ah2-cc">{int(c.get("count") or 0)}</span>'
            f'<span class="ah2-cs">{escape(_exp_preview(str(c.get("preview") or "")))}</span></div>'
            for c in e["cats"]
        )
    else:
        rows = '<div class="ah2-empty">暂无经验，对话中会自动沉淀</div>'
    head_stat = f'{e["cat_count"]} 类 · {_fmt_chars(e["total"])} 条'
    return (
        '<section class="ah2-pn">'
        '<div class="ah2-ph"><span class="ah2-pt">经验</span>'
        f'{_sw_html(on, aid, "experience", sw_anim)}</div>'
        f'<div class="ah2-stat"><b>{head_stat}</b>{_off_note(on)}</div>'
        f'<div class="ah2-lst">{rows}</div>'
        '<div class="ah2-pf">'
        f'{_button("整理经验", ACTION_ORGANIZE, aid + "|experience", tip="生成整理提示词填入输入框，不自动发送")}'
        f'{_button("全部经验 ›", ACTION_OPEN, aid + "|experience", cls="ah2-b ah2-link")}'
        "</div></section>"
    )

def _button(
    label: str, action: str, content: str, *, cls: str = "ah2-b", tip: str = ""
) -> str:
    tip_attr = f' data-tip="{escape(tip)}"' if tip else ""
    return (
        f'<button type="button" class="{cls} context-tag" data-type="{action}" '
        f'data-content="{escape(content)}"{tip_attr}>{escape(label)}</button>'
    )


def _avatar(mgr, a) -> str:
    uri = _avatar_data_uri(a.id, mgr)
    if uri:
        return f'<img class="ah2-av" src="{uri}" alt="">'
    initial = escape(((a.name or a.id)[:1] or "?").upper())
    return f'<span class="ah2-av ah2-av-fb" aria-hidden="true">{initial}</span>'


def _render_picker(mgr, assistants, sel) -> tuple[str, str]:
    name = escape(sel.name or sel.id)
    avatar = _avatar(mgr, sel)
    badge = '<span class="ah2-tag">主助手</span>' if sel.primary else ""
    if len(assistants) == 1:
        return f'<div class="ah2-identity">{avatar}<span class="ah2-name">{name}</span>{badge}</div>', ""

    options = []
    for a in assistants:
        active = a.id == sel.id
        status = "当前" if active else "主助手" if a.primary else ""
        tag = f'<span class="ah2-tag">{status}</span>' if status else ""
        options.append(
            f'<button type="button" class="ah2-option context-tag" '
            f'aria-current="{str(active).lower()}" data-welcome-focus="ah2-picker" '
            f'data-type="{ACTION_SELECT}" data-content="{escape(a.id)}">'
            f'<span>{escape(a.name or a.id)}</span>{tag}</button>'
        )
    # 选择器展开时覆盖预览，不改变欢迎卡高度；使用原生 summary 的键盘行为。
    picker = (
        '<details class="ah2-picker" name="ah2-assistants">'
        f'<summary class="ah2-identity" id="ah2-picker" data-welcome-focus="ah2-picker" aria-label="切换助手，当前：{name}">'
        f'{avatar}<span class="ah2-name">{name}</span>{badge}'
        '<span class="ah2-arrow" aria-hidden="true">▾</span></summary>'
        f'<div class="ah2-options" role="group" aria-label="可选助手">{"".join(options)}</div></details>'
    )
    return picker, "" if sel.primary else _button(
        "设为主助手", ACTION_PRIMARY, sel.id, cls="ah2-b ah2-link",
        tip="未指定助手时使用此助手，适用于所有会话",
    )


_CSS = """<style>
.ah2{max-width:100%;color:var(--text);font-family:inherit;font-size:var(--ah-fss);line-height:1.55;border:1px solid var(--border);border-radius:12px;background:var(--panel)}
.ah2 button,.ah2 summary{font-family:inherit;box-sizing:border-box}
.ah2 button:focus-visible,.ah2 summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.ah2-top{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px 16px;padding:13px 15px;border-bottom:1px solid var(--border);border-radius:11px 11px 0 0;background:transparent}
.ah2-current,.ah2-picker{min-width:0;max-width:100%}
.ah2-caption{display:block;color:var(--text-muted);font-size:var(--ah-fsn);margin:0 0 3px 1px}
.ah2-picker{position:relative}
.ah2-identity{display:flex;align-items:center;gap:7px;min-width:0;padding:3px 4px;border-radius:8px;color:var(--text);list-style:none}
.ah2-picker summary{cursor:pointer}
.ah2-picker summary:hover,.ah2-picker[open] summary{background:var(--row-hover)}
.ah2-picker summary::-webkit-details-marker{display:none}
.ah2-name{min-width:0;overflow-wrap:anywhere;font-size:calc(var(--ah-fs) + 1px);font-weight:650}
.ah2-tag{flex:none;padding:0 5px;border-radius:5px;background:var(--accent-soft-strong);color:var(--accent-text);font-size:var(--ah-fsn);white-space:nowrap}
.ah2-arrow{color:var(--text-muted)}
.ah2-av{flex:none;width:var(--ah-av);height:var(--ah-av);border-radius:9px;object-fit:cover;background:var(--accent-soft-strong)}
.ah2-av-fb{display:grid;place-items:center;color:var(--accent-text);font-size:var(--ah-fs);font-weight:700}
.ah2-options{position:absolute;z-index:5;inset-inline-start:0;top:calc(100% + 4px);width:max-content;min-width:100%;max-width:min(280px,calc(100vw - 64px));max-height:min(14em,35vh);overflow:auto;padding:5px;box-sizing:border-box;border:1px solid var(--border-strong);border-radius:10px;background:var(--panel-elevated,var(--panel));box-shadow:0 5px 16px var(--accent-glow)}
.ah2-option.context-tag{display:flex;align-items:center;justify-content:space-between;gap:6px;width:100%;margin:0;padding:6px 8px;border:0;border-radius:6px;background:transparent;color:var(--text);text-align:left;overflow-wrap:anywhere;font-size:var(--ah-fss)}
.ah2-option.context-tag:hover,.ah2-option.context-tag[aria-current="true"]{background:var(--row-hover)}
.ah2-actions,.ah2-tools,.ah2-pf{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.ah2-tools{padding:0 11px 9px}
.ah2-b.context-tag{display:inline-flex;align-items:center;justify-content:center;min-height:28px;max-width:100%;margin:0;padding:3px 9px;border:1px solid var(--border-strong);border-radius:8px;background:var(--panel);color:var(--text-secondary);font-size:var(--ah-fss);line-height:1.35;white-space:normal}
.ah2-b.context-tag:hover{background:var(--row-hover);color:var(--text)}
.ah2-top .ah2-b{min-height:32px}
.ah2-b.ah2-go{background:var(--accent-soft-strong);border-color:var(--accent-border-weak);color:var(--accent-text);font-weight:700}
.ah2-b.ah2-go:hover{background:var(--accent-soft);color:var(--accent-text)}
.ah2-b.ah2-link{background:transparent;border-color:transparent;color:var(--accent-text);font-weight:600}
.ah2-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,270px),1fr));align-items:start;gap:10px;padding:10px}
.ah2-pn{display:flex;min-width:0;flex-direction:column;gap:6px;padding:11px 13px;border-radius:10px;background:var(--panel-soft)}
.ah2-ph{display:flex;align-items:center;justify-content:space-between;gap:8px}
.ah2-pt{font-size:calc(var(--ah-fs) + 1px);font-weight:650}
.ah2-seg{display:flex;align-self:flex-start;flex-wrap:wrap;gap:3px;padding:2px;border-radius:8px;background:var(--accent-soft)}
.ah2-seg .ah2-tb{min-height:22px;padding:1px 9px;margin:0;border:0;border-radius:6px;background:transparent;color:var(--text-secondary);font-size:var(--ah-fsn);line-height:1.4}
.ah2-seg .ah2-tb[aria-pressed="true"],.ah2-seg .ah2-tb:hover{background:var(--accent-soft-strong);color:var(--accent-text)}
.ah2-seg .ah2-tb[aria-pressed="true"]{font-weight:700}
.ah2-sw{position:relative;flex:0 0 auto;margin:0;padding:0;width:36px;height:20px;border:1px solid var(--border-strong);border-radius:999px;background:var(--row-hover);cursor:pointer;box-sizing:border-box}
.ah2 .ah2-sw{margin:0;padding:0}
.ah2-sw::after{content:'';position:absolute;top:1px;left:1px;width:16px;height:16px;border-radius:50%;background:var(--text-muted);opacity:.65;transition:left .16s ease,background .16s ease}
.ah2 .ah2-sw.on{background:var(--ah-c);border-color:var(--ah-c)}
.ah2-sw.on::after{left:17px;background:#fff;opacity:1}
/* 开关重渲会替换 DOM，点击后的首次渲染用关键帧补上滑动动画。 */
@keyframes ah2SwToOff{from{left:17px;background:#fff;opacity:1}}
@keyframes ah2SwToOn{from{left:1px;background:var(--text-muted);opacity:.65}}
@keyframes ah2SwTrackToOn{from{background:var(--row-hover)}}
@keyframes ah2SwTrackToOff{from{background:var(--ah-c);border-color:var(--ah-c)}}
.ah2-sw.anim::after{animation:ah2SwToOff .16s ease}
.ah2-sw.anim.on::after{animation:ah2SwToOn .16s ease}
.ah2-sw.anim.on{animation:ah2SwTrackToOn .16s ease}
.ah2-sw.anim:not(.on){animation:ah2SwTrackToOff .16s ease}
.ah2-stat{display:flex;align-items:baseline;flex-wrap:wrap;gap:0 8px;color:var(--text-muted);font-size:var(--ah-fsn)}
.ah2-stat b{color:var(--text);font-weight:600}
.ah2-stat .ah2-warn{color:var(--danger)}
.ah2-meter{height:3px;margin:5px 0;border-radius:999px;background:var(--border);overflow:hidden}
.ah2-meter i{display:block;height:100%;border-radius:999px;background:var(--ah-c)}
.ah2-meter i.over{background:var(--danger)}
.ah2-seclist{margin:3px 0;color:var(--text-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:var(--ah-fsn)}
.ah2-it,.ah2-cat{display:grid;align-items:baseline;gap:5px;padding:2px 0;min-width:0}
.ah2-it{grid-template-columns:6px minmax(0,1fr) auto}
.ah2-it-log{grid-template-columns:auto minmax(0,1fr)}
.ah2-dot{align-self:center;width:5px;height:5px;border-radius:50%;background:var(--ah-c)}
.ah2-dot.emotional{background:var(--accent-warm)}
.ah2-tx,.ah2-cn,.ah2-cs{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary)}
.ah2-cat{grid-template-columns:minmax(0,auto) auto minmax(0,1fr)}
.ah2-id,.ah2-tm,.ah2-day,.ah2-empty{color:var(--text-muted);font-size:var(--ah-fsn)}
.ah2-day{margin-top:3px}
.ah2-cc{padding:0 5px;border-radius:6px;background:var(--accent-soft-strong);color:var(--accent-text);font-size:var(--ah-fsn)}
.ah2-pf{padding-top:6px;border-top:1px solid var(--border)}
.ah2 [data-tip]{position:relative}
.ah2 [data-tip]:hover::before{content:attr(data-tip);position:absolute;left:0;bottom:calc(100% + 4px);z-index:3;width:max-content;max-width:200px;padding:4px 7px;border:1px solid var(--border-strong);border-radius:7px;background:var(--panel-elevated,var(--panel));color:var(--text);font-size:var(--ah-fsn);font-weight:400;line-height:1.45;white-space:normal;text-align:left;pointer-events:none}
.ah2 .ah2-sw[data-tip]:hover::before{top:calc(100% + 4px);bottom:auto;left:auto;right:0}
</style>"""


def render_welcome_panel(ctx: Optional[dict] = None) -> str:
    """欢迎卡片「助手」tab 的完整 HTML。"""
    try:
        from assistant_hub_manager import AssistantManager

        mgr = AssistantManager.get_instance()
        # 技能可能刚直接写盘创建了助手：按根目录 mtime 增量重载后再取列表
        mgr.ensure_fresh()
        assistants = mgr.list_assistants_sorted_by_stable()
    except Exception as e:
        logger.debug(f"[assistant_hub] 欢迎卡片助手数据读取失败: {e}")
        return ""
    if not assistants:
        return '<div class="welcome-empty">暂无助手，可在标题栏「助手」中创建。</div>'

    ctx = ctx or {}
    window_id = str(ctx.get("window_id") or "")
    workdir = str(ctx.get("project_root") or "")
    project_name = str(ctx.get("project_name") or "")
    if not project_name and workdir:
        try:
            project_name = Path(workdir).name
        except Exception:
            project_name = ""

    sel = mgr.get(selected_aid(window_id))
    if sel is None:
        sel = next((a for a in assistants if a.primary), assistants[0])
    color = sel.color or "#7C3AED"

    try:
        from drifox_zero.sdk import scale_font_size, scale_icon_size

        # 欢迎卡片是入口卡片，字号比正文小一档仍要可读：fs=主标题、fss=次级、
        # fsn=辅助。助手条卡片名在 CSS 里用 calc(var(--ah-fs)+1px) 再抬一档。
        fs = scale_font_size(13)
        fss = scale_font_size(12)
        fsn = scale_font_size(11)
        av = scale_icon_size(30)
    except Exception:
        fs, fss, fsn, av = 13, 12, 11, 30

    data = _collect(mgr, sel, workdir, project_name)
    mem_on = bool(getattr(sel, "memory_enabled", False))
    exp_on = bool(getattr(sel, "experience_enabled", False))

    mem_pane = _render_memory_pane(
        data, sel.id, mem_on, selected_tab(window_id),
        _take_toggle_anim(window_id, sel.id, "memory"),
    )
    exp_pane = _render_experience_pane(
        data, sel.id, exp_on, _take_toggle_anim(window_id, sel.id, "experience")
    )
    picker, promote = _render_picker(mgr, assistants, sel)
    edit = _button("编辑助手", ACTION_OPEN, sel.id)
    chat = _button("用此助手对话 ›", ACTION_INSERT, sel.name or sel.id, cls="ah2-b ah2-go")
    create = _button(
        "＋ 新建助手", ACTION_NEW, "", cls="ah2-b ah2-link", tip="填入创建请求，发送后由助手引导你完成设置"
    )
    manage = _button("助手中心 ›", ACTION_OPEN, sel.id, cls="ah2-b ah2-link")
    return (
        f'<div class="ah2" style="--ah-fs:{fs}px;--ah-fss:{fss}px;--ah-fsn:{fsn}px;'
        f'--ah-av:{av}px;--ah-c:{escape(color)}">'
        '<div class="ah2-top"><div class="ah2-current">'
        f'<span class="ah2-caption">当前助手</span>{picker}</div>'
        f'<div class="ah2-actions">{edit}{chat}</div></div>'
        f'<div class="ah2-grid">{mem_pane}{exp_pane}</div>'
        f'<div class="ah2-tools">{create}{manage}{promote}</div>'
        f"{_CSS}</div>"
    )
