"""旧历史模块的预览、置顶拆分与拼音匹配兼容入口。历史页由 history_web_page 注册。"""

import os

from drifox_zero.sdk import format_relative_time, get_message_preview

__all__ = ["format_relative_time", "get_message_preview", "split_pinned_entries"]


def split_pinned_entries(entries: list[tuple], exclude_index: int | None = None) -> tuple:
    """置顶按时间降序；排除项和其他会话保留输入顺序。"""
    pinned, rest = [], []
    for entry in entries:
        index, session = entry
        (pinned if index != exclude_index and session.get("pinned") else rest).append(entry)
    pinned.sort(key=lambda item: item[1].get("last_time", ""), reverse=True)
    return pinned, rest


def _matches_search(session: dict, search_text: str, pinyin_cache: dict | None = None) -> bool:
    """沿用历史卡片的标题、预览、分支、全拼与首字母匹配语义。"""
    term = (search_text or "").lower().replace(" ", "")
    title = str(session.get("title") or "")
    preview = str(session.get("preview") or "")
    if not term or term in title.lower() or term in preview.lower():
        return True
    path = (session.get("worktree_path") or "").rstrip("/\\")
    if path and term in os.path.basename(path).lower():
        return True

    sid = session.get("session_id")
    cached = pinyin_cache.get(sid) if sid and pinyin_cache is not None else None
    # ID 不变时仍可能重命名或更新首问。仅对同一份内容复用音节。
    if not cached or cached.get("title") != title or cached.get("preview") != preview:
        try:
            from pypinyin import lazy_pinyin

            cached = {"title": title, "preview": preview}
            for key, text in (("title", title), ("preview", preview)):
                parts = lazy_pinyin(text)
                cached[key + "_pinyin"] = "".join(parts).lower()
                cached[key + "_initials"] = "".join(p[0] for p in parts if p).lower()
        except Exception:
            # 缺少可选字典时已完成子串和分支匹配。
            return False
        if sid and pinyin_cache is not None:
            pinyin_cache[sid] = cached
    return any(term in cached[key] for key in ("title_pinyin", "preview_pinyin", "title_initials", "preview_initials"))
