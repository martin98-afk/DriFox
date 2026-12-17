# -*- coding: utf-8 -*-
"""流式增量扫描状态（T-012 设计 / T-014 实现，T-026 改为状态机）。

背景
----
流式渲染每帧会调用 5~6 个「全量 O(n) 扫描」函数（`_tail_before_unclosed_block`、
`_svg_stream_prefix`、`_has_prose_markup`、`_v2_live_slice`、`_scan_chart_fences`
与 backtick 奇偶校验）。文本涨到 MB 级后，每帧对整篇重扫 → 总耗时 O(n²)：实测
4.67MB 档 `perform_update` 167 次共 2384ms（单次 p95 27ms）。

实现策略：**携带状态，不用重扫补洞**
----------------------------------
T-026 复核确认，任何「从某个 anchor 重扫一段」的方案都必须补 4 个初态
（chart fence 已打开 / tag 跨批 / 4 反引号内嵌 3 反引号 / svg 已打开），
补洞的改动量等于状态机，且每个洞都是「漏判 → 内容泄漏」级别。

因此本模块让 `StreamScan` 自身携带结构状态，`advance` 只吃新增字节：

- `fence_marker` / `chart_pos`：复刻 `_scan_chart_fences` 的行级状态机（一行只处理
  首个围栏标记、开栏按 `` `{3,} `` / `~{3,}` 记录完整 marker、同 marker 前缀闭合）；
- `tag_states`：复刻 `_last_unpaired_open_pos` 的 `(depth, first_open)`，逐字符推进，
  跨批半 token（`<thi` + `nk>`）靠「最后一个 `<` 若是真前缀就原地保留」处理；
- `svg_anchor`：已确认「全部 svg/style/围栏结构闭合」的前缀，增量调
  `_svg_stream_prefix` 时从这里起算，回退点保留最后一个 `<` / `` ` `` / `~` 本身
  （半 token 不越过）；
- `backticks`：非重叠 ``` 出现位置（与 `str.count` 同口径），跨批回退 2 字符；
- `prose`：重叠窗 + 行首对齐窗口跑 `_has_prose_markup` 同一份正则；
- `slice_to`：从上一帧切点起算（`_extract_closed_segments` 的 break 位置稳定，
  未闭合块会停在那里，不越过）。

`tail_cut` / `chart_fence` 直接由状态机给出，不再每帧跑 `_tail_before_unclosed_block`
全量扫描；`svg_cut` 由 `svg_anchor` 增量给出。三项结果与全量函数逐项相等，由
`tests/widgets/test_stream_scan_consistency.py` 的所有用例锁定。

契约
----
- `advance(text)` 吃入「追加后的全文」，返回新状态，不修改自身。
- `advance` 收到比 `n` 短的文本必须 `raise ValueError`（文本被整体改写/回退时缓存
  必须失效，由 `CodeWebViewer._markdown_text` 的 property setter 负责清空）。
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, replace
__all__ = ["StreamScan"]

# `_NEXT_LINE_MARKUP` 的 `\d+` 可能被切断：回退窗覆盖实际列表编号长度。
_PROSE_OVERLAP = 16
# 与 `CodeWebViewer._has_prose_markup` 的字符集合一致（单字符，无跨批问题）。
_PROSE_CHARS = "`~*#<>[]_|$\\&"


def _core():
    """延迟取 card_render_core 的扫描函数：避免模块级循环导入。"""
    from app.widgets import card_render_core as core

    return core


def _has_prose_markup(text: str) -> bool:
    from app.widgets.card_viewers import CodeWebViewer

    return CodeWebViewer._has_prose_markup(text)


def _live_slice_min_chars() -> int:
    from app.widgets.card_viewers import CodeWebViewer

    return int(CodeWebViewer._LIVE_SLICE_MIN_CHARS)


def _tag_pairs() -> tuple:
    """当前生效的协议标签对：`((name, open_tag, close_tag), ...)`。"""
    names = ("think", "tool") + tuple(_core()._registered_tag_names_safe())
    return tuple((name, f"<{name}>", f"</{name}>") for name in names)


@dataclass(frozen=True)
class StreamScan:
    """流式增量扫描状态（不可变；`advance` 返回新实例）。

    Attributes:
        n: 已扫描到的全文长度（== 产生该状态时的 `len(text)`）。
        tail_cut: `len(_tail_before_unclosed_block(text))` 的缓存值。
        svg_cut: `len(_svg_stream_prefix(text))` 的缓存值。
        prose: `CodeWebViewer._has_prose_markup(text)` 的缓存值（一旦 True 保持）。
        slice_to: `_v2_live_slice` 在 base=0 口径下的结果（绝对偏移）。
        tags: 当前未闭合的协议标签名元组（诊断用）。
        fence: `(marker, 开栏偏移)`；marker 非空表示停在围栏内（诊断用）。
        chart_fence: `_scan_chart_fences(text)` 的结果 `(first_unclosed_pos, inside)`。
        nl2_last: 最后一个 `"\\n\\n"` 的起点（无则 -1）。
        seg_end: 最后一个已闭合稳定段的末尾（绝对偏移）。
        slice_verified_upto: 已验证稳定的切片上界（与 slice_to 同步推进）。
        fence_marker: 内部量——围栏状态机当前 marker（空 = 不在围栏内）。
        fence_open_pos: 内部量——当前围栏的开栏偏移（-1 = 无）。
        fence_lang: 内部量——当前围栏的语言标记（小写）。
        chart_pos: 内部量——当前未闭合渲染型围栏起点（-1 = 无）。
        fence_line_pos: 内部量——围栏状态机已处理到的行边界。
        tag_states: 内部量——`((tag, depth, first_open), ...)`。
        tag_upto: 内部量——标签状态机已处理到的位置。
        svg_anchor: 内部量——svg 结构全闭合的已确认前缀。
        backtick_upto: 内部量——``` 位置已收集到的位置。
        backticks: 内部量——` ``` ` 的非重叠出现位置（升序）。
        scanned: 累计实际扫描字节数（埋点：`scan_amplification = scanned / n`）。
    """

    n: int = 0
    tail_cut: int = 0
    svg_cut: int = 0
    prose: bool = False
    slice_to: int = 0
    tags: tuple = ()
    fence: tuple = ("", -1)
    chart_fence: tuple = (-1, False)
    nl2_last: int = -1
    seg_end: int = 0
    slice_verified_upto: int = 0
    fence_marker: str = ""
    fence_open_pos: int = -1
    fence_lang: str = ""
    chart_pos: int = -1
    fence_line_pos: int = 0
    tag_states: tuple = ()
    tag_upto: int = 0
    svg_pending: tuple = ()
    backtick_upto: int = 0
    backticks: tuple = ()
    scanned: int = 0
    long_fence: bool = False

    # ── 构造 ──

    @classmethod
    def initial(cls) -> "StreamScan":
        return cls()

    @classmethod
    def full(cls, text: str) -> "StreamScan":
        """全量构造：走与 `advance` 完全相同的状态机路径（首帧）。

        两套入口共用同一份围栏/标签/svg/切片判定，不会出现「full 与 advance
        口径分叉」；四个状态机（fence/tag/svg/backtick）随首帧初始化，下一帧
        只扫新增字节。
        """
        text = text or ""
        if not text:
            return cls()
        return cls().advance(text)
    # ── 增量推进 ──

    def advance(self, text: str) -> "StreamScan":
        """吃入「追加后的全文」，返回新状态。

        Raises:
            ValueError: `len(text) < self.n`（文本被截短/整体改写，缓存必须失效）。
        """
        text = text or ""
        size = len(text)
        if size < self.n:
            raise ValueError(f"文本长度缩水（{size} < {self.n}）：缓存已失效，需重新全量扫描")
        if size == self.n:
            return self

        pairs = _tag_pairs()
        # ① 围栏状态机（行级）：只吃完整行，尾行用「预览态」参与输出。
        line_pos, marker, open_pos, chart_pos, lang = _advance_fences(
            text,
            self.fence_line_pos,
            self.fence_marker,
            self.fence_open_pos,
            self.chart_pos,
            self.fence_lang,
        )
        if line_pos < size:
            # 尾行（还没换行）：从快照重放一次，只用于输出态，不提交。
            _, out_marker, out_open, out_chart, out_lang = _advance_fences(
                text, line_pos, marker, open_pos, chart_pos, lang, include_partial=True
            )
        else:
            out_marker, out_open, out_chart, out_lang = marker, open_pos, chart_pos, lang

        # ② 标签状态机：注册表变化时整表重建（罕见，一次性 O(n)）。
        # ② 标签状态机：注册表变化时整表重建（罕见，一次性 O(n)）。
        states = self.tag_states
        tag_pos = self.tag_upto
        if tuple(state[0] for state in states) != tuple(pair[0] for pair in pairs):
            states = tuple((name, 0, 0, -1, -1, -1) for name, _o, _c in pairs)
            tag_pos = 0
        tag_pos, states = _advance_tags(text, tag_pos, states, pairs)
        tag_open = tuple(
            first for (_n, _delta, depth, first, _lo, _lc) in states if depth > 0 and first >= 0
        )

        chart_fence = (out_chart, bool(out_marker))
        # 早退口径必须与 `_has_unclosed_think_or_tool` 一致：think/tool 用「开闭计数差」，
        # 注册 tag 用「最后 open 之后没有 close」+ 尾部半截标签正则。只看深度会让
        # 「开启数 == 闭合数但深度 > 0」的文本（嵌套错位）在本侧截尾、全量不截。
        if _tag_unclosed(states) or _partial_tag_tail(text) or out_chart >= 0:
            tail_cut = min(size, out_chart if out_chart >= 0 else size, *tag_open)
        else:
            tail_cut = size
        svg_cut, svg_pending = _advance_svg(text, self.svg_pending)

        # ④ prose：重叠窗 + 行首对齐。
        prose, prose_upto = _advance_prose(text, self.n, self.prose)

        # ⑤ ``` 位置（非重叠计数，供切片奇偶校验）。
        backticks, backtick_upto = _advance_backticks(text, self.backtick_upto, self.backticks)

        # ⑥ 段落切点：从上一帧切点起算（未闭合块会停在那里，不越过）。
        # 回退 3 字符：4 连反引号/波浪可能跨批（"```" + "`"），只看新增段会漏。
        _lf_from = max(0, self.n - 3)
        long_fence = self.long_fence or "````" in text[_lf_from:] or "~~~~" in text[_lf_from:]
        slice_to = _slice_to(
            text, self.slice_to, tail_cut, svg_cut, chart_fence, backticks, marker, open_pos, long_fence
        )

        # ⑦ 本帧实际扫描量（埋点）：各状态机推进起点里最靠前的那个到末尾。
        _svg_from = self.svg_pending[3] if self.svg_pending else size
        _scanned = size - min(self.fence_line_pos, self.tag_upto, _svg_from, self.slice_to)

        # ⑧ 最后一个空行起点（跨批回退 1 字符覆盖 "\n"+"\n"）。
        nl2 = text.find("\n\n", max(0, self.nl2_last, self.n - 1))
        nl2_last = nl2 if nl2 >= 0 else self.nl2_last

        return replace(
            self,
            n=size,
            tail_cut=tail_cut,
            svg_cut=svg_cut,
            prose=prose,
            slice_to=slice_to,
            fence=(out_marker, out_open),
            chart_fence=chart_fence,
            nl2_last=nl2_last,
            seg_end=max(self.seg_end, slice_to),
            slice_verified_upto=max(self.slice_verified_upto, slice_to),
            fence_marker=marker,
            fence_open_pos=open_pos,
            tags=tuple(
                name
                for (name, delta, _d, _f, last_open, last_close) in states
                if _count_unclosed(name, delta, last_open, last_close)
            ),
            fence_lang=lang,
            chart_pos=chart_pos,
            fence_line_pos=line_pos,
            tag_states=states,
            tag_upto=tag_pos,
            svg_pending=svg_pending,
            backtick_upto=backtick_upto,
            backticks=backticks,
            scanned=self.scanned + max(0, _scanned),
            long_fence=long_fence,
        )


# ── 围栏状态机（复刻 `_scan_chart_fences` 的行级语义）──

def _apply_fence_line(stripped, start, marker, open_pos, chart_pos, lang):
    """应用一行围栏标记的状态转换（`stripped` 已去掉行首尾空白）。"""
    core = _core()
    if not marker:
        opening = core._CHART_FENCE_OPEN_RE.match(stripped)
        marker = opening.group(1) if opening else stripped[:3]
        lang = opening.group(2).strip().lower() if opening else ""
        open_pos = start
        if opening and core._is_render_fence_lang(opening.group(2)):
            chart_pos = start
    elif stripped.startswith(marker):
        marker = ""
        open_pos = -1
        chart_pos = -1
        lang = ""
    return marker, open_pos, chart_pos, lang


def _advance_fences(text: str, pos: int, marker: str, open_pos: int, chart_pos: int, lang: str, include_partial: bool = False) -> tuple:
    """按围栏标记跳跃推进（无标记的行由 C 级 search 跳过，不逐行扫）。

    语义与 `_scan_chart_fences` 逐项一致：一行只认首个标记、标记前必须是空白、
    开栏记录完整 marker（`{3,}`）、同 marker 前缀即闭合。

    `include_partial=True` 时把「还没换行的尾行」也应用进返回值（只用于输出态，
    调用方不提交它）；False 时尾行留给下一帧重算。
    """
    core = _core()
    size = len(text)
    while True:
        match = core._CHART_FENCE_MARK_RE.search(text, pos)
        if match is None:
            # 回退 2 字符覆盖跨批半截标记（"``" + "`"）；行内单反引号不会被
            # 钉死（旧实现回退到区间内最后一个反引号，会让推进点永久停在文本中间）。
            return max(pos, size - 2), marker, open_pos, chart_pos, lang
        start = match.start()
        end = text.find("\n", start)
        line_start = text.rfind("\n", 0, start) + 1
        if line_start != start and not text[line_start:start].isspace():
            if end < 0:
                return line_start, marker, open_pos, chart_pos, lang
            pos = end
            continue
        if end < 0:
            if include_partial:
                marker, open_pos, chart_pos, lang = _apply_fence_line(
                    text[start:size].strip(), start, marker, open_pos, chart_pos, lang
                )
            return line_start, marker, open_pos, chart_pos, lang
        marker, open_pos, chart_pos, lang = _apply_fence_line(
            text[start:end].strip(), start, marker, open_pos, chart_pos, lang
        )
        pos = end


# ── 标签状态机（复刻 `_last_unpaired_open_pos`）──
def _advance_tags(text: str, pos: int, states: tuple, pairs: tuple) -> tuple:
    """逐字符推进标签状态，返回 `(新位置, 新状态)`。

    每项为 `(name, delta, depth, first_open, last_open, last_close)`：
    - `delta`：开标签次数 − 闭标签次数（全量 `count` 口径，think/tool 早退用）；
    - `depth` / `first_open`：`_last_unpaired_open_pos` 的深度与最外层未闭合开标签；
    - `last_open` / `last_close`：注册 tag 的「最后 open 之后有无 close」判据。
    """
    size = len(text)
    upto = _safe_tag_upto(text, pos, size, pairs)
    if upto <= pos:
        return pos, states
    data = list(states)
    i = pos
    while i < upto:
        if text[i] != "<":
            i += 1
            continue
        hit = False
        for idx, (_name, open_tag, close_tag) in enumerate(pairs):
            if text.startswith(open_tag, i):
                name, delta, depth, first, last_open, last_close = data[idx]
                data[idx] = (
                    name, delta + 1, depth + 1, i if depth == 0 else first, i, last_close
                )
                i += len(open_tag)
                hit = True
                break
            if text.startswith(close_tag, i):
                name, delta, depth, first, last_open, last_close = data[idx]
                if depth > 0:
                    depth -= 1
                    first = -1 if depth == 0 else first
                data[idx] = (name, delta - 1, depth, first, last_open, i)
                i += len(close_tag)
                hit = True
                break
        if not hit:
            i += 1
    return i, tuple(data)


def _count_unclosed(name: str, delta: int, last_open: int, last_close: int) -> bool:
    """`_has_unclosed_think_or_tool` 的单标签口径（think/tool 与注册 tag 不同）。"""
    if name in ("think", "tool"):
        return delta > 0
    return last_open >= 0 and last_close < last_open


def _tag_unclosed(states: tuple) -> bool:
    return any(_count_unclosed(name, delta, lo, lc) for (name, delta, _d, _f, lo, lc) in states)


def _partial_tag_tail(text: str) -> bool:
    """尾部半截协议标签：`_has_unclosed_registered_tag` 的宽松拦口径。"""
    core = _core()
    return core._PARTIAL_TAG_TAIL_RE.search(text[-core._PARTIAL_TAG_TAIL_WINDOW:]) is not None



def _safe_tag_upto(text: str, pos: int, size: int, pairs: tuple) -> int:
    """可安全推进到的位置：最后一个 `<` 若是某标签的真前缀则原地保留。"""
    i = text.rfind("<", pos, size)
    if i < 0:
        return size
    tail = text[i:]
    for _name, open_tag, close_tag in pairs:
        for token in (open_tag, close_tag):
            if len(tail) < len(token) and token.startswith(tail):
                return i
    return size


# ── svg 前缀 ──
#
# `_svg_stream_prefix` 是「顺序扫到第一个未闭合结构就返回前缀」。切片复用行不通：
# 切片头会被当成行首（`<svg` / 围栏分支全带 `^ {0,3}`），且切片以孤立闭合行开头
# 时会被误判成 svg 围栏开栏。这里复刻它的主循环，把「卡住的结构」持久化：
# `svg_pending = (kind, start, meta, search_from)`，下帧从 search_from 续扫该结构。

_SVG_STYLE_CLOSE_RE = re.compile(r"</style\s*>", re.I)


def _advance_svg(text: str, pending: tuple) -> tuple:
    """返回 `(svg_cut, 新 pending)`。"""
    core = _core()
    size = len(text)
    pos = 0
    if pending:
        kind, start, meta, search_from = pending
        if kind == "fence":
            # 围栏开标记可能随追加变长（"```" -> "`````"）：每帧从 start 重解析 meta，
            # meta 未变时沿用增量 search_from（闭合行搜索只扫新增部分）。
            rematch = core._SVG_STREAM_MARK.search(text, start)
            if rematch is None or rematch.start() != start:
                pos = start
            else:
                token = rematch.group().lstrip().lower()
                line_end = text.find("\n", rematch.end())
                info = text[rematch.end(): line_end if line_end >= 0 else size].strip().lower()
                new_meta = (token, info, line_end >= 0)
                if new_meta != meta:
                    meta = new_meta
                    search_from = line_end + 1 if line_end >= 0 else size
                end = _svg_try_close(text, "fence", start, meta, search_from)
                if end is None:
                    new_from = _svg_search_from(text, "fence", search_from, size)
                    return _svg_cut_of("fence", start, meta, size), (
                        "fence", start, meta, new_from
                    )
                pos = end
        else:
            end = _svg_try_close(text, kind, start, meta, search_from)
            if end is None:
                if kind != "partial":
                    new_from = _svg_search_from(text, kind, search_from, size)
                    return _svg_cut_of(kind, start, meta, size), (kind, start, meta, new_from)
                # 半 token：后续字符可能让它不再匹配（"<t" 不是任何标记），重新 search。
                pos = start
            else:
                pos = end
    while True:
        match = core._SVG_STREAM_MARK.search(text, pos)
        if match is None:
            return size, ()
        token = match.group().lstrip().lower()
        start = match.start()
        if token[0] in "`~":
            line_end = text.find("\n", match.end())
            info = text[match.end(): line_end if line_end >= 0 else size].strip().lower()
            meta = (token, info, line_end >= 0)
            search_from = line_end + 1 if line_end >= 0 else size
            end = _svg_try_close(text, "fence", start, meta, search_from)
            if end is None:
                new_from = _svg_search_from(text, "fence", search_from, size)
                return _svg_cut_of("fence", start, meta, size), ("fence", start, meta, new_from)
            pos = end
        elif token == "<style":
            end = _svg_try_close(text, "style", start, None, start + len("<style"))
            if end is None:
                return start, ("style", start, None, size)
            pos = end
        elif token == "<svg":
            end = core._svg_block_end(text, start)
            if end is None:
                return start, ("svg", start, None, size)
            pos = end
        else:
            # 末尾半截 `<` / `<s` / `<sty`：等后续字符决定，不截断。
            return start, ("partial", start, None, start)


def _svg_try_close(text: str, kind: str, start: int, meta, search_from: int):
    """结构已闭合则返回闭合末尾偏移，否则 None。"""
    core = _core()
    if kind == "fence":
        token, _info, _has_line_end = meta
        close = re.compile(
            r"^ {0,3}" + re.escape(token[0]) + "{" + str(len(token)) + r",}[ \t]*$", re.M
        )
        end = close.search(text, search_from)
        return end.end() if end else None
    if kind == "style":
        end = _SVG_STYLE_CLOSE_RE.search(text, search_from)
        return end.end() if end else None
    if kind == "svg":
        return core._svg_block_end(text, start)
    return None


def _svg_search_from(text: str, kind: str, search_from: int, size: int) -> int:
    """未闭合结构的续扫起点：围栏行首 / style 当前位置 / 半 token 原地。"""
    if kind == "style":
        return size
    if kind in ("fence", "svg"):
        nl = text.rfind("\n", 0, size)
        return max(search_from, nl + 1)
    return search_from


def _svg_cut_of(kind: str, start: int, meta, size: int) -> int:
    """未闭合结构对应的 `svg_cut`（与 `_svg_stream_prefix` 的返回口径一致）。"""
    if kind == "fence":
        _token, info, has_line_end = meta
        # 与 `_svg_stream_prefix` 同口径：只有 info 就是 svg、或整行尚未成形且
        # info 是 svg 的前缀时才截断；其余未闭合围栏不截（普通代码照常显示）。
        return start if info == "svg" or (not has_line_end and "svg".startswith(info)) else size
    return start


# ── prose ──

def _advance_prose(text: str, prev_n: int, prev_prose: bool) -> tuple:
    """返回 `(prose, prose_upto)`。

    只扫新增窗口（回退 16 字符覆盖被切断的 `\\d+`），不做行首对齐整行拷贝：
    无换行的中文长段落 line_start 恒为 0，旧实现每帧都是 O(n) 全文扫描。
    """
    size = len(text)
    if prev_prose:
        return True, size
    start = max(0, prev_n - _PROSE_OVERLAP)
    seg = text[start:]
    if any(ch in seg for ch in _PROSE_CHARS):
        return True, size
    from app.widgets.card_viewers import CodeWebViewer

    if (start == 0 or text[start - 1] == "\n") and CodeWebViewer._FIRST_LINE_MARKUP.match(seg):
        return True, size
    if CodeWebViewer._NEXT_LINE_MARKUP.search(seg):
        return True, size
    return False, size


# ── ``` 位置 ──

def _collect_backticks(text: str, pos: int) -> tuple:
    out = []
    i = text.find("```", pos)
    while i >= 0:
        out.append(i)
        i = text.find("```", i + 3)
    return tuple(out)


def _advance_backticks(text: str, upto: int, previous: tuple) -> tuple:
    """返回 `(新的 ``` 位置元组, 新位置)`。

    从**最后一个命中点**续扫：贪心非重叠序列对后缀重扫稳定，与从 0 扫逐项
    相等（`upto - 2` 重扫会让 "````"+"`" 这类 run 内奇偶翻车）。
    """
    resume = previous[-1] if previous else max(0, upto - 2)
    kept = previous[:-1] if previous else ()
    return kept + _collect_backticks(text, resume), len(text)


def _count_backticks_upto(backticks: tuple, cut: int) -> int:
    return bisect.bisect_left(backticks, cut)


# ── 段落切点 ──

def _seg_has_protocol_tag(seg: str) -> bool:
    """切片内是否出现协议块标签（含注册 tag 的开/闭标记）。"""
    if "<" not in seg:
        return False
    for _name, open_tag, close_tag in _tag_pairs():
        if open_tag in seg or close_tag in seg:
            return True
    return False


def _slice_to(text: str, base: int, tail_cut: int, svg_cut: int, chart_fence: tuple, backticks: tuple, fence_marker: str = "", fence_open_pos: int = -1, long_fence: bool = False) -> int:
    """`_v2_live_slice` 的 base=0 口径增量实现（与全量逐项等价）。

    无未闭合围栏时走快速路径：切点 = 守卫上界内最后一个 `\n\n` 之后（C 级 rfind），
    不再逐段跑 `_extract_closed_segments`。4+ 反引号容器与未闭合围栏仍走全量扫描：
    前者两套围栏状态机口径不同（`_extract_closed_segments` 只认前 3 字符），后者
    成本就是围栏本身长度、闭合后自动恢复线性。
    """
    size = len(text)
    if base >= size:
        return base
    if base > 0 and text[base - 1] != "\n":
        return base
    limit = min(tail_cut, svg_cut)
    if chart_fence[0] >= 0:
        limit = min(limit, chart_fence[0])
    if fence_marker and fence_open_pos >= 0:
        limit = min(limit, fence_open_pos)
    seg = text[base:limit]
    if fence_marker or long_fence or _seg_has_protocol_tag(seg):
        # 围栏/协议块在场：段级闭合判定交给全量扫描（段级 think 平衡比全文 count
        # 更严，4 反引号容器两套围栏口径也不同）。
        try:
            stable_len, _segs = _core()._extract_closed_segments(text[base:])
        except Exception:  # noqa: BLE001 - 与全量实现同口径：扫描失败退回 base
            return base
        cut = base + stable_len
    else:
        nl2 = text.rfind("\n\n", base, limit)
        cut = nl2 + 2 if nl2 >= 0 else base
    if cut <= base:
        return base
    if cut - base < _live_slice_min_chars():
        return base
    # 三道守卫（用增量状态代替全量切片校验）：
    #   ① ``` 计数为偶数（切点不在未闭合代码块内）
    #   ② 切点不越过「第一个未闭合 think/tool/tag 或渲染型 fence」起点
    #   ③ 切点不越过 SVG 可排版前缀
    if _count_backticks_upto(backticks, cut) % 2:
        return base
    if cut > tail_cut or cut > svg_cut:
        return base
    if chart_fence[0] >= 0 and cut > chart_fence[0]:
        return base
    return cut
