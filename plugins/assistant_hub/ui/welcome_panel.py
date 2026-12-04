# -*- coding: utf-8 -*-
"""welcome_panel.py — 欢迎卡片「助手」tab 的面板渲染。

布局（2026-12-04 用户定稿）：
- 上：记忆（全局 / 项目 / 日志三段切换）+ 经验 双面板，纯内容预览；
- 下：助手条（自动换行）+ 固定操作位（管理 / 用某助手对话）。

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

_PREVIEW_ROWS = 3       # 全局 / 项目各展示几条（高度优先）
_LOG_DAYS = 2           # 日志段展示最近几天
_LOG_ROWS = 2           # 每天最多几条
_EXP_ROWS = 5           # 经验展示几个分类
_MAX_AGENTS = 8         # 助手区最多铺 8 张卡，超出折成「更多」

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
        f'<span class="ah2-sw {state}{" anim" if anim else ""} context-tag" '
        f'data-type="{ACTION_TOGGLE}" data-content="{escape(aid)}|{kind}" '
        f'data-tip="{escape(tip)}" role="switch" aria-checked="{"true" if on else "false"}"></span>'
    )


def _off_note(on: bool) -> str:
    return "" if on else '<span class="ah2-off-inline">已关闭 · 不注入对话</span>'


def _render_memory_pane(d: Dict[str, Any], aid: str, on: bool, color: str, sw_anim: bool = False) -> str:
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

    return (
        f'<section class="ah2-pn" style="--ah-c:{color}">'
        f'<div class="ah2-ph"><span class="ah2-pt">记忆</span>'
        f'<span class="ah2-seg">'
        f'<label class="ah2-tb" for="ah2-mg" data-type="{ACTION_TAB}" data-content="global">全局</label>'
        f'<label class="ah2-tb" for="ah2-mp" data-type="{ACTION_TAB}" data-content="project">项目</label>'
        f'<label class="ah2-tb" for="ah2-md" data-type="{ACTION_TAB}" data-content="daily">日志</label>'
        f"</span>{_sw_html(on, aid, 'memory', sw_anim)}</div>"
        f"{pg}{pp}{pd}"
        f'<div class="ah2-pf">'
        f'<span class="ah2-b ah2-b-pri context-tag" data-type="{ACTION_ORGANIZE}" data-content="{escape(aid)}|memory" data-tip="生成整理提示词填入输入框，不自动发送">整理记忆</span>'
        f'<span class="ah2-b context-tag" data-type="{ACTION_OPEN}" data-content="{escape(aid)}|memory">全部记忆</span>'
        f'<span class="ah2-meta">项目 {_fmt_chars(d["project"]["used"])} / {_fmt_chars(d["project"]["limit"])}</span>'
        f"</div></section>"
    )


def _render_experience_pane(d: Dict[str, Any], aid: str, on: bool, color: str, sw_anim: bool = False) -> str:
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
    off = "" if on else '<span class="ah2-off">已关闭注入 · 预览照常</span>'
    return (
        f'<section class="ah2-pn" style="--ah-c:{color}">'
        f'<div class="ah2-ph"><span class="ah2-pt">经验</span>'
        f'<span class="ah2-ps">{head_stat}</span>{off}{_sw_html(on, aid, "experience", sw_anim)}</div>'
        f'<div class="ah2-lst ah2-cats">{rows}</div>'
        f'<div class="ah2-pf">'
        f'<span class="ah2-b ah2-b-pri context-tag" data-type="{ACTION_ORGANIZE}" data-content="{escape(aid)}|experience" data-tip="压缩重复条目、合并同类，生成提示词填入输入框">整理经验</span>'
        f'<span class="ah2-b context-tag" data-type="{ACTION_OPEN}" data-content="{escape(aid)}|experience">全部经验</span>'
        f'<span class="ah2-meta">模型自主维护</span>'
        f"</div></section>"
    )


_ACCESS_LABELS = {
    "full": "全量",
    "coding": "编码",
    "readonly": "只读",
    "minimal": "极简",
    "search": "仅搜索",
    "none": "无工具",
}


def _render_agent_card(mgr, a, selected: bool) -> str:
    name = a.name or a.id
    color = a.color or "#7C3AED"
    uri = _avatar_data_uri(a.id, mgr)
    access = _ACCESS_LABELS.get(getattr(a, "tool_access", "") or "full", "全量")
    try:
        tokens = int(mgr.prompt_stats(a.id).get("tokens_est", 0) or 0)
    except Exception:
        tokens = 0
    token_txt = f"{tokens / 1000:.1f}k" if tokens >= 1000 else str(tokens)
    if uri:
        avatar = f'<img class="ah2-av" src="{uri}" alt="" style="border-color:{color}"/>'
    else:
        avatar = (
            f'<span class="ah2-av ah2-av-fb" style="background:{color}">'
            f"{(name[:1] or '?').upper()}</span>"
        )
    badge = '<i class="ah2-tag">主助手</i>' if a.primary else ""
    # 非主助手时给一个就地提权入口：埋在卡片内部的 .context-tag 先于外层被
    # _closestTag 命中，点它只提权，不会连带切换上方配置。卡片宽 200px 打底，
    # 文字按钮会把名字挤没，故收一个星形圆点（悬停有提示）。
    promote = ""
    if not a.primary:
        promote = (
            f'<span class="ah2-promote context-tag" data-type="{ACTION_PRIMARY}" '
            f'data-content="{escape(a.id)}" data-tip="设为主助手：不 @ 时的默认身份，全会话生效" '
            f'role="button" aria-label="设为主助手">★</span>'
        )
    cls = "ah2-ag context-tag on" if selected else "ah2-ag context-tag"
    if promote:
        cls += " has-promote"
    return (
        f'<div class="{cls}" style="--ah-c:{color};--ah-cb:{color}1f;--ah-cbr:{color}7a;'
        f'--ah-csh:{color}29" data-type="{ACTION_SELECT}" data-content="{escape(a.id)}">'
        f"{avatar}"
        f'<span class="ah2-am"><span class="ah2-an"><span class="ah2-nt">{escape(name)}</span>{badge}</span>'
        f'<span class="ah2-as">{access} · {token_txt} tokens</span></span>'
        f"{promote}"
        f"</div>"
    )


_CSS = """<style>
.ah2{position:relative;max-width:100%;color:var(--text);font-family:inherit;font-size:var(--ah-fsn);line-height:1.55}
.ah2>input{position:absolute;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none}
.ah2-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:12px}
.ah2-pn{display:flex;flex-direction:column;padding:10px 14px;border:1px solid var(--border);border-radius:14px;background:var(--panel-elevated);box-sizing:border-box}
.ah2-ph{display:flex;align-items:center;flex-wrap:wrap;margin:0 0 7px;padding:0}
.ah2-off{order:2;flex:0 0 100%;margin-top:2px;font-size:var(--ah-fsn);color:var(--text-muted)}
.ah2-pt{font-size:var(--ah-fs);font-weight:600;letter-spacing:.3px;color:var(--text)}
.ah2-ps{margin-left:10px;font-size:var(--ah-fsn);color:var(--text-muted)}
.ah2-seg{display:inline-flex;margin-left:12px;padding:2px;border-radius:999px;background:var(--accent-soft)}
.ah2-seg .ah2-tb{padding:1px 10px;margin:0;border:0;border-radius:999px;font-size:var(--ah-fsn);line-height:17px;color:var(--text-muted);cursor:pointer}
#ah2-mg:checked~.ah2-grid label[for="ah2-mg"],
#ah2-mp:checked~.ah2-grid label[for="ah2-mp"],
#ah2-md:checked~.ah2-grid label[for="ah2-md"]{background:var(--accent-soft-strong);color:var(--text);font-weight:600}
.ah2-sw{order:1;position:relative;flex:0 0 auto;margin:0 0 0 auto;padding:0;width:36px;height:20px;border:1px solid var(--border-strong);border-radius:999px;background:var(--row-hover);cursor:pointer;box-sizing:border-box;vertical-align:middle}
.ah2-sw::after{content:'';position:absolute;top:1px;left:1px;width:16px;height:16px;border-radius:50%;background:var(--text-muted);opacity:.65;transition:left .16s ease,background .16s ease}
.ah2-sw.on{background:var(--ah-c);border-color:var(--ah-c)}
.ah2-sw.on::after{left:17px;background:#fff;opacity:1}
/* 开关切换后整块 HTML 会被重渲，新 DOM 没有旧值可过渡 → CSS transition 永远
   不播放，用户看到的开关是直接跳过去的。用户点击的那一次渲染会给该旋钮打
   .anim，用 keyframes 把这 160ms 的位移/上色补出来。 */
@keyframes ah2SwToOff{from{left:17px;background:#fff;opacity:1}}
@keyframes ah2SwToOn{from{left:1px;background:var(--text-muted);opacity:.65}}
@keyframes ah2SwTrackToOn{from{background:var(--row-hover)}}
@keyframes ah2SwTrackToOff{from{background:var(--ah-c);border-color:var(--ah-c)}}
.ah2-sw.anim::after{animation:ah2SwToOff .16s ease}
.ah2-sw.anim.on::after{animation:ah2SwToOn .16s ease}
.ah2-sw.anim.on{animation:ah2SwTrackToOn .16s ease}
.ah2-sw.anim:not(.on){animation:ah2SwTrackToOff .16s ease}
.ah2-pane{display:none}
#ah2-mg:checked~.ah2-grid .ah2-pg,
#ah2-mp:checked~.ah2-grid .ah2-pp,
#ah2-md:checked~.ah2-grid .ah2-pd{display:flex;flex-direction:column;flex:1;min-height:0}
.ah2-stat{display:flex;align-items:baseline;flex-wrap:wrap;margin:0 0 5px;font-size:var(--ah-fsn);color:var(--text-muted)}
.ah2-stat b{margin-right:8px;font-size:var(--ah-fss);font-weight:600;color:var(--text)}
.ah2-stat span{margin-right:10px}
.ah2-stat .ah2-warn{color:var(--danger)}
.ah2-stat .ah2-off{color:var(--text-muted);opacity:.9}
.ah2-meter{height:4px;margin:0 0 7px;border-radius:999px;background:var(--border);overflow:hidden}
.ah2-meter i{display:block;height:100%;border-radius:999px;background:var(--ah-c)}
.ah2-meter i.over{background:var(--danger)}
.ah2-seclist{margin:0 0 5px;font-size:var(--ah-fsn);color:var(--text-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ah2-chip{display:inline-flex;align-items:center;margin:3px 0 3px 7px;padding:2px 8px;border:1px solid var(--border);border-radius:999px;font-size:var(--ah-fsn);color:var(--text-secondary)}
.ah2-chip b{margin-left:4px;font-weight:600;color:var(--text)}
.ah2-dot{display:inline-block;flex:none;width:6px;height:6px;margin-right:6px;border-radius:50%}
.ah2-dot.rational{background:var(--ah-c)}
.ah2-dot.emotional{background:var(--accent-warm)}
.ah2-lst{flex:1 1 auto;min-height:0;overflow:hidden;margin:0 -5px}
.ah2-it{display:grid;grid-template-columns:8px minmax(0,1fr) auto;align-items:baseline;padding:2px 5px;border-radius:7px}
.ah2-it-log{grid-template-columns:42px minmax(0,1fr)}
.ah2-it:hover{background:var(--row-hover)}
.ah2-tx{margin-left:2px;font-size:var(--ah-fss);color:var(--text-secondary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ah2-id{margin-left:10px;font-size:9.5px;color:var(--text-muted)}
.ah2-tm{font-size:9.5px;color:var(--text-muted)}
.ah2-day{margin:5px 0 1px;padding-left:5px;font-size:9.5px;letter-spacing:.05em;color:var(--text-muted)}
.ah2-cat{display:grid;grid-template-columns:96px 26px minmax(0,1fr);align-items:center;padding:2px 5px;border-radius:7px}
.ah2-cat:hover{background:var(--row-hover)}
.ah2-cn{font-size:var(--ah-fss);font-weight:500;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ah2-cc{justify-self:start;padding:0 6px;border-radius:999px;background:var(--accent-soft-strong);color:var(--accent-text);font-size:9.5px;line-height:15px}
.ah2-cs{margin-left:8px;font-size:var(--ah-fsn);color:var(--text-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ah2-empty{padding:6px 5px;font-size:var(--ah-fsn);color:var(--text-muted)}
.ah2-note{display:flex;align-items:center;flex-wrap:wrap;margin:4px 0 10px;padding-top:8px;border-top:1px dashed var(--border);font-size:var(--ah-fsn);color:var(--text-muted)}
.ah2-note b{margin-right:6px;font-weight:600;color:var(--text-secondary)}
.ah2-pf{display:flex;align-items:center;flex-wrap:wrap;row-gap:6px;margin-top:auto;padding-top:5px}
.ah2-b{display:inline-flex;align-items:center;height:26px;white-space:nowrap;padding:0 12px;margin:0 8px 0 0;border:1px solid var(--border);border-radius:9px;font-size:var(--ah-fss);color:var(--text-secondary);cursor:pointer;box-sizing:border-box;vertical-align:middle}
.ah2-b:hover{background:var(--row-hover);color:var(--text)}
.ah2-b-pri{border-color:var(--ah-c);background:var(--ah-c);color:#fff;font-weight:500}
.ah2-b-pri:hover{background:var(--ah-c);color:#fff;opacity:.88}
.ah2-meta{margin-left:auto;font-size:var(--ah-fsn);color:var(--text-muted);white-space:nowrap}
.ah2-bar{display:flex;align-items:center;flex-wrap:wrap;row-gap:6px;margin:8px 0 5px}
.ah2-bt{font-size:calc(var(--ah-fs) + 1px);font-weight:600;letter-spacing:.3px;white-space:nowrap}
.ah2-bn{margin-left:9px;font-size:calc(var(--ah-fsn) + 1px);color:var(--text-muted);white-space:nowrap}
.ah2-sp{flex:1}
.ah2-more{display:inline-flex;align-items:center;height:26px;white-space:nowrap;padding:0 10px;margin:0 8px 0 0;border:0;border-radius:7px;font-size:var(--ah-fsn);color:var(--text-muted);cursor:pointer}
.ah2-more:hover{background:var(--row-hover);color:var(--text)}
.ah2-go{display:inline-flex;align-items:center;height:28px;white-space:nowrap;padding:0 14px;margin:0;border:0;border-radius:9px;background:var(--ah-c);color:#fff;font-size:var(--ah-fss);font-weight:500;cursor:pointer}
.ah2-go:hover{opacity:.88}
.ah2-ags{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:8px}
.ah2-ag{display:flex;align-items:center;min-width:0;padding:6px 10px;margin:0;border:1px solid var(--border);border-radius:12px;background:var(--panel-elevated);cursor:pointer;box-sizing:border-box;transition:background .16s ease,border-color .16s ease,box-shadow .16s ease,transform .16s ease}
.ah2-ag:hover{background:var(--row-hover);border-color:var(--border-strong);transform:translateY(-1px);z-index:20}
.ah2-ag-new{border-style:dashed;background:transparent;color:var(--text-muted)}
.ah2-ag-new:hover{border-color:var(--ah-c);color:var(--text)}
.ah2-plus{flex:0 0 auto;width:var(--ah-av);height:var(--ah-av);margin-right:10px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:var(--ah-fs);line-height:1;border:1px dashed var(--border-strong);box-sizing:border-box;color:var(--text-muted)}
.ah2-ag-new:hover .ah2-plus{border-color:var(--ah-c);color:var(--ah-c)}
.ah2-ag.on{background:var(--ah-cb);border-color:var(--ah-cbr);box-shadow:0 3px 14px var(--ah-csh)}
/* 就地提权星标：平时隐藏，悬停卡片才出现（不抢「单击切配置」的主语义）。
   尺寸 22px/字号 14px 保证出现时看得清，竖向居中。 */
.ah2-ag{position:relative}
.ah2-promote{position:absolute;top:50%;right:12px;display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;margin:0;padding:0;border:0;border-radius:50%;background:var(--ah-cb);font-size:14px;line-height:1;color:var(--ah-c);cursor:pointer;opacity:0;transform:translateY(-50%);transition:opacity .16s ease,transform .16s ease,box-shadow .16s ease}
.ah2-ag:hover .ah2-promote{opacity:1}
.ah2-promote:hover{transform:translateY(-50%) scale(1.12);box-shadow:0 2px 8px var(--ah-csh)}
/* 自绘 hover 提示：不用 title —— WebEngine 的原生 title 气泡在浅色主题下仍是
   黑底白字，Qt 主题管不到它。宽度必须用 width:max-content：绝对定位元素宽度为
   auto 时按 shrink-to-fit 收窄到父容器宽（卡片里只剩几十像素），中文会被逐字
   折成竖排。
   ⚠ 必须排除 .ah2-promote：它自身就是 absolute（靠 top:50% + translateY 在卡
   片内居中），本规则的 position:relative 与 .ah2-promote 同权重且写在其后，
   会把它降级回 flex item —— 于是它挤占卡片右侧宽度、top:50% 改成相对自身偏移，
   整颗星掉到卡片下沿之外（实测 centerOffset=26px）。 */
.ah2 [data-tip]:not(.ah2-promote){position:relative}
.ah2 [data-tip]:hover::before{content:attr(data-tip);position:absolute;left:0;top:calc(100% + 6px);z-index:30;width:max-content;max-width:260px;padding:5px 9px;border:1px solid var(--border-strong);border-radius:8px;background:var(--panel-elevated);color:var(--text);font-size:var(--ah-fsn);font-weight:400;line-height:1.45;letter-spacing:0;white-space:normal;text-align:left;box-shadow:0 8px 22px rgba(0,0,0,.18);pointer-events:none}
/* 助手条上的提示向上展开：卡片位于页面中下部，向下展开会顶到
   body.welcome-page 的 overflow 边界被裁掉。向上则落在记忆面板的留白上。 */
.ah2-ag [data-tip]:hover::before{top:auto;bottom:calc(100% + 6px)}
/* 开关与星标都贴在面板/卡片右端，左对齐的提示会横出容器 → 右对齐（权重需高过
   带 [data-tip] 的通用规则） */
.ah2 .ah2-sw[data-tip]:hover::before,
.ah2 .ah2-promote[data-tip]:hover::before{left:auto;right:0;max-width:240px}
.ah2-av{flex:0 0 auto;width:var(--ah-av);height:var(--ah-av);margin-right:10px;border-radius:50%;object-fit:cover;border:2px solid transparent;box-sizing:border-box;background:var(--accent-soft-strong)}
.ah2-av-fb{display:flex;align-items:center;justify-content:center;font-size:var(--ah-fs);font-weight:700;color:#fff;border:0}
.ah2-am{flex:1;min-width:0}
/* 有提权星标的卡才给右侧让位（星标绝对定位，否则会压在名字/副标末端） */
.ah2-ag.has-promote .ah2-am{padding-right:26px}
.ah2-an{display:flex;align-items:center;min-width:0;font-size:calc(var(--ah-fs) + 1px);font-weight:600;color:var(--text)}
.ah2-nt{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ah2-tag{flex:none;margin-left:6px;padding:0 6px;border-radius:999px;font-style:normal;font-size:calc(var(--ah-fsn) - 1px);font-weight:500;line-height:16px;border:1px solid var(--ah-cbr);color:var(--ah-c)}
.ah2-as{display:block;margin-top:2px;font-size:calc(var(--ah-fsn) + 1px);color:var(--text-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
@media (max-width:720px){.ah2-bn{display:none}.ah2-ps{margin-left:8px}}
</style>"""


def render_welcome_panel(ctx: Optional[dict] = None) -> str:
    """欢迎卡片「助手」tab 的完整 HTML（上预览、下助手条）。"""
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
        from app.plugins.sdk import scale_font_size, scale_icon_size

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
        data, sel.id, mem_on, color, _take_toggle_anim(window_id, sel.id, "memory")
    )
    exp_pane = _render_experience_pane(
        data, sel.id, exp_on, color, _take_toggle_anim(window_id, sel.id, "experience")
    )
    shown = assistants[:_MAX_AGENTS]
    extra = len(assistants) - len(shown)
    cards = "".join(_render_agent_card(mgr, a, a.id == sel.id) for a in shown)
    if extra > 0:
        cards += (
            f'<div class="ah2-ag ah2-ag-more context-tag" data-type="{ACTION_OPEN}" '
            f'data-content="{escape(sel.id)}"><span class="ah2-am">'
            f'<span class="ah2-an"><span class="ah2-nt">还有 {extra} 个助手</span></span>'
            f'<span class="ah2-as">进助手中心查看全部</span></span></div>'
        )
    cards += (
        f'<div class="ah2-ag ah2-ag-new context-tag" data-type="{ACTION_NEW}" data-content="" '
        f'data-tip="用对话描述你要的助手，创建提示词会填进输入框">'
        f'<span class="ah2-plus">+</span>'
        f'<span class="ah2-am"><span class="ah2-an"><span class="ah2-nt">新建助手</span></span>'
        f'<span class="ah2-as">描述人设与用途，自动落配置</span></span></div>'
    )
    sel_name = escape(sel.name or sel.id)
    tab = selected_tab(window_id)

    bar = (
        '<div class="ah2-bar">'
        '<span class="ah2-bt">助手</span>'
        '<span class="ah2-bn">单击切换上方配置 · 开关只影响注入</span>'
        '<span class="ah2-sp"></span>'
        f'<span class="ah2-more context-tag" data-type="{ACTION_OPEN}" data-content="{escape(sel.id)}" data-tip="在助手中心编辑这个助手">编辑助手 ›</span>'
        f'<span class="ah2-go context-tag" data-type="{ACTION_INSERT}" data-content="{sel_name}">'
        f"用 {sel_name} 对话 ›</span>"
        "</div>"
    )

    return (
        f'<div class="ah2" style="--ah-fs:{fs}px;--ah-fss:{fss}px;--ah-fsn:{fsn}px;'
        f'--ah-av:{av}px;--ah-c:{color}">'
        f'<input type="radio" name="ah2-memtab" id="ah2-mg"{" checked" if tab == "global" else ""}>'
        f'<input type="radio" name="ah2-memtab" id="ah2-mp"{" checked" if tab == "project" else ""}>'
        f'<input type="radio" name="ah2-memtab" id="ah2-md"{" checked" if tab == "daily" else ""}>'
        f'<div class="ah2-grid">{mem_pane}{exp_pane}</div>'
        f"{bar}"
        f'<div class="ah2-ags">{cards}</div>'
        f"{_CSS}"
        "</div>"
    )
