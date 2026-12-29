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
  首个围栏标记、开栏按 `` `{3,} `` / `~{3,}` 记录完整 marker、同 marker 的独立行闭合）；
- `tag_states`：复刻 `_last_unpaired_open_pos` 的 `(depth, first_open)`，逐字符推进，
  跨批半 token（`<thi` + `nk>`）靠「最后一个 `<` 若是真前缀就原地保留」处理；
- `svg_pending`：未闭合结构记录起点和续扫位置，普通正文只回看行首缩进与半截围栏；
- `backticks`：非重叠 ``` 出现位置（与 `str.count` 同口径），跨批回退 2 字符；
- `prose`：重叠窗 + 行首对齐窗口跑 `_has_prose_markup` 同一份正则；
- `slice_to`：从上一帧切点起算（`_extract_closed_segments` 的 break 位置稳定，
  未闭合块会停在那里，不越过）。

`tail_cut` / `chart_fence` 直接由状态机给出，不再每帧跑 `_tail_before_unclosed_block`
全量扫描；`svg_cut` 由 `svg_pending` 增量给出。三项结果与全量函数逐项相等，由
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
from functools import lru_cache

__all__ = ["StreamScan"]

# `_NEXT_LINE_MARKUP` 的 `\d+` 可能被切断：回退窗覆盖实际列表编号长度。
_PROSE_OVERLAP = 16
# 与 `CodeWebViewer._has_prose_markup` 的字符集合一致（单字符，无跨批问题）。
_PROSE_CHARS = "`~*#<>[]_|$\\&"


def _core():
    """延迟取 card_render_core 的扫描函数：避免模块级循环导入。"""
    from . import card_render_core as core

    return core


def _has_prose_markup(text: str) -> bool:
    from .card_viewers import CodeWebViewer

    return CodeWebViewer._has_prose_markup(text)


def _live_slice_min_chars() -> int:
    from .card_viewers import CodeWebViewer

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
        svg_anchor: 上轮已确认无需重扫的前缀长度。
        svg_pending: 内部量——等待闭合或等待换行确认的结构。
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
    svg_anchor: int = 0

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
            _, out_marker, out_open, out_chart, _ = _advance_fences(
                text, line_pos, marker, open_pos, chart_pos, lang, include_partial=True
            )
        else:
            out_marker, out_open, out_chart = marker, open_pos, chart_pos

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
        svg_cut, svg_pending, svg_anchor = _advance_svg(text, self.svg_pending, self.svg_anchor)

        # ④ prose：重叠窗 + 行首对齐。
        prose, prose_upto = _advance_prose(text, self.n, self.prose)

        # ⑤ ``` 位置（非重叠计数，供切片奇偶校验）。
        backticks, backtick_upto = _advance_backticks(text, self.backtick_upto, self.backticks)

        # ⑥ 段落切点：从上一帧切点起算（未闭合块会停在那里，不越过）。
        # 回退 3 字符：4 连反引号/波浪可能跨批（"```" + "`"），只看新增段会漏。
        _lf_from = max(0, self.n - 3)
        long_fence = self.long_fence or text.find("````", _lf_from) >= 0 or text.find("~~~~", _lf_from) >= 0
        # 空行是唯一切段边界。无候选时不要重扫整个未闭合段，跨批换行只需回看一个字符。
        nl2 = text.rfind("\n\n", max(0, self.n - 1))
        nl2_last = nl2 if nl2 >= 0 else self.nl2_last
        slice_to = self.slice_to
        if nl2_last >= slice_to:
            slice_to = _slice_to(
                text, slice_to, tail_cut, svg_cut, chart_fence, backticks, marker, open_pos, long_fence
            )

        # ⑦ 本帧实际扫描量（埋点）：各状态机推进起点里最靠前的那个到末尾。
        _svg_from = self.svg_pending[3] if self.svg_pending else self.svg_anchor
        slice_from = self.slice_to if nl2_last >= self.slice_to else max(0, self.n - 1)
        _scanned = size - min(self.fence_line_pos, self.tag_upto, _svg_from, slice_from)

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
            svg_anchor=svg_anchor,
            backtick_upto=backtick_upto,
            backticks=backticks,
            scanned=self.scanned + max(0, _scanned),
            long_fence=long_fence,
        )


# ── 围栏状态机（复刻 `_scan_chart_fences` 的行级语义）──

def _apply_fence_line(line, start, marker, open_pos, chart_pos, lang):
    """处理已确认缩进匹配的围栏候选行。"""
    core = _core()
    if not marker:
        stripped = line.lstrip()
        opening = core._CHART_FENCE_OPEN_RE.match(stripped)
        if opening:
            marker = opening.group(1)
        else:
            match = core._FENCE_MARKER_RE.match(stripped)
            assert match is not None  # 调用方已匹配行首围栏。
            marker = match.group()
        lang = opening.group(2).strip().lower() if opening else ""
        open_pos = start
        if opening and core._is_render_fence_lang(opening.group(2)):
            chart_pos = start
    elif line == marker:
        marker = ""
        open_pos = -1
        chart_pos = -1
        lang = ""
    return marker, open_pos, chart_pos, lang


def _advance_fences(
    text: str, pos: int, marker: str, open_pos: int, chart_pos: int, lang: str, include_partial: bool = False
) -> tuple:
    """按围栏标记跳跃推进，只检查包含完整候选标记的行。

    语义与 `_scan_chart_fences` 逐项一致：一行只认首个标记、标记前必须是空白、
    开栏记录完整 marker（`{3,}`）、同 marker 的独立行闭合。

    `include_partial=True` 时把「还没换行的尾行」也应用进返回值（只用于输出态，
    调用方不提交它）；False 时尾行留给下一帧重算。
    """
    core = _core()
    size = len(text)
    for line_start, start, end in core._fence_line_marks(text, pos):
        if line_start != start and not text[line_start:start].isspace():
            if end < 0:
                return line_start, marker, open_pos, chart_pos, lang
            pos = end
            continue
        if end < 0 and not include_partial:
            return line_start, marker, open_pos, chart_pos, lang
        if not marker or core._matches_fence_indent(text, open_pos, line_start, start):
            marker, open_pos, chart_pos, lang = _apply_fence_line(
                text[start : end if end >= 0 else size].rstrip(), start, marker, open_pos, chart_pos, lang
            )
        if end < 0:
            return line_start, marker, open_pos, chart_pos, lang
        pos = end
    # 只回看两个字符，覆盖跨批的半截标记。
    return max(pos, size - 2), marker, open_pos, chart_pos, lang


# ── 标签状态机（复刻 `_last_unpaired_open_pos`）──
@lru_cache(maxsize=8)
def _tag_matcher(pairs: tuple):
    """缓存完整标记到状态下标的映射。键只包含当前协议名与标记，不持有插件或消息。"""
    tokens = {}
    for idx, (_, opening, closing) in enumerate(pairs):
        # 插件与内置标签同名时，仍只推进最先注册的那一项。
        tokens.setdefault(opening, (idx, True))
        tokens.setdefault(closing, (idx, False))
    return re.compile("|".join(map(re.escape, tokens))), tokens


def _advance_tags(text: str, pos: int, states: tuple, pairs: tuple) -> tuple:
    """只对完整协议标记推进状态，返回 `(新位置, 新状态)`。

    每项为 `(name, delta, depth, first_open, last_open, last_close)`：
    - `delta`：开标签次数 − 闭标签次数（全量 `count` 口径，think/tool 早退用）；
    - `depth` / `first_open`：`_last_unpaired_open_pos` 的深度与最外层未闭合开标签；
    - `last_open` / `last_close`：注册 tag 的「最后 open 之后有无 close」判据。
    """
    size = len(text)
    upto = _safe_tag_upto(text, pos, size, pairs)
    if upto <= pos:
        return pos, states
    i = text.find("<", pos, upto)
    if i < 0:
        return upto, states
    pattern, tokens = _tag_matcher(pairs)
    data = list(states)
    for match in pattern.finditer(text, i, upto):
        i = match.start()
        idx, opening = tokens[match.group()]
        name, delta, depth, first, last_open, last_close = data[idx]
        if opening:
            data[idx] = (name, delta + 1, depth + 1, i if depth == 0 else first, i, last_close)
        else:
            if depth > 0:
                depth -= 1
                if depth == 0:
                    first = -1
            data[idx] = (name, delta - 1, depth, first, last_open, i)
    return upto, tuple(data)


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
    for _name, open_tag, close_tag in pairs:
        for token in (open_tag, close_tag):
            if size - i < len(token) and token.startswith(text[i:]):
                return i
    return size


# ── svg 前缀 ──
#
# `_svg_stream_prefix` 是「顺序扫到第一个未闭合结构就返回前缀」。切片复用行不通：
# 切片头会被当成行首（`<svg` / 围栏分支全带 `^ {0,3}`），且切片以孤立闭合行开头
# 时会被误判成 svg 围栏开栏。这里复刻它的主循环，把「卡住的结构」持久化：
# `svg_pending = (kind, start, meta, search_from)`，下帧从 search_from 续扫该结构。

_SVG_STYLE_CLOSE_RE = re.compile(r"</style\s*>", re.I)
_SVG_TAG_START = re.compile(r"<!--|</?svg(?=[\s/>])", re.I)


def _advance_svg_body(text: str, state: tuple, pos: int) -> tuple[int | None, tuple, int]:
    """保留嵌套深度、未闭合注释及待定标签起点，属性引号仍由全量渲染规则处理。"""
    core = _core()
    depth, in_comment, tag_start = state
    size = len(text)
    while True:
        if in_comment:
            end = text.find("-->", pos)
            if end < 0:
                return None, (depth, True, -1), max(pos, size - 2)
            pos = end + 3
            in_comment = False
        if tag_start < 0:
            match = _SVG_TAG_START.search(text, pos)
            if match is None:
                # 最长的待定前缀是 </svg，下一包的首字符决定它是否为标签。
                return None, (depth, False, -1), max(pos, size - 5)
            pos = match.start()
            if text.startswith("<!--", pos):
                in_comment = True
                pos += 4
                continue
            tag_start = pos
        # 属性可能跨越很多分块。只有又出现 > 时才需要解析整个标签。
        if text.find(">", pos) < 0:
            return None, (depth, False, tag_start), size
        tag = core._SVG_TAG.match(text, tag_start)
        if tag is None:
            if text.find("<", tag_start + 1) < 0:
                return None, (depth, False, tag_start), size
            # 未闭合的引号可能使后续标记变成属性内容。整帧回退，保留开头供追加后复核。
            return None, (), tag_start
        if text.startswith("</", tag_start):
            depth -= 1
        elif not text.startswith("/>", tag.end() - 2):
            depth += 1
        pos = tag.end()
        if depth == 0:
            return pos, (), pos
        tag_start = -1


# 已匹配的半截标签由 pending 保留。尚未匹配的围栏最多有 3 个缩进空格和 2 个标记。
_SVG_OVERLAP = 5


def _advance_svg(text: str, pending: tuple, anchor: int) -> tuple:
    """返回可显示的末尾、尚未闭合的结构和下次可直接跳过的前缀长度。

    保留原文绝对位置以维持行首语义。已确认的闭合标签不需复读，
    仍可能因后续字符改变的闭栏和残缺属性则保留开头供下帧复核。
    """
    core = _core()
    size = len(text)
    pos = anchor
    if not pending:
        if text.find("<", pos) < 0 and text.find("```", pos) < 0 and text.find("~~~", pos) < 0:
            return size, (), max(pos, size - _SVG_OVERLAP)
    else:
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
                    resume = _svg_search_from(text, "fence", search_from, size)
                    return _svg_cut_of("fence", start, meta, size), ("fence", start, meta, resume), anchor
                if end == size:
                    return size, (), start
                pos = end
        elif kind == "svg":
            end, meta, resume = _advance_svg_body(text, meta, search_from)
            if end is None:
                if not meta:
                    return len(core._svg_stream_prefix(text)), (), start
                return start, ("svg", start, meta, resume), anchor
            pos = end
        else:
            end = _svg_try_close(text, kind, start, meta, search_from)
            if end is None:
                if kind != "partial":
                    new_from = _svg_search_from(text, kind, search_from, size)
                    return _svg_cut_of(kind, start, meta, size), (kind, start, meta, new_from), anchor
                # 半 token：后续字符可能让它不再匹配（"<t" 不是任何标记），重新 search。
                pos = start
            else:
                pos = end
    while True:
        match = core._SVG_STREAM_MARK.search(text, pos)
        if match is None:
            return size, (), max(pos, size - _SVG_OVERLAP)
        token = match.group().lstrip().lower()
        start = match.start()
        anchor = start
        if token[0] in "`~":
            line_end = text.find("\n", match.end())
            info = text[match.end(): line_end if line_end >= 0 else size].strip().lower()
            meta = (token, info, line_end >= 0)
            search_from = line_end + 1 if line_end >= 0 else size
            end = _svg_try_close(text, "fence", start, meta, search_from)
            if end is None:
                resume = _svg_search_from(text, "fence", search_from, size)
                return _svg_cut_of("fence", start, meta, size), ("fence", start, meta, resume), anchor
            if end == size:
                # 包尾的闭栏当前可显示，下一包若继续写同一行则需从开栏重新判定。
                return size, (), anchor
            pos = end
        elif match.end() == size:
            # <svg 和 <style 后续可能接普通标识符，见到分隔符后再确认。
            return start, ("partial", start, None, start), anchor
        elif token == "<style":
            end = _svg_try_close(text, "style", start, None, match.end())
            if end is None:
                resume = _svg_search_from(text, "style", match.end(), size)
                return start, ("style", start, None, resume), anchor
            pos = end
        elif token == "<svg":
            end, meta, resume = _advance_svg_body(text, (0, False, -1), start)
            if end is None:
                if not meta:
                    return len(core._svg_stream_prefix(text)), (), start
                return start, ("svg", start, meta, resume), anchor
            pos = end
        else:
            # 末尾半截 `<` / `<s` / `<sty`：等后续字符决定，不截断。
            return start, ("partial", start, None, start), anchor


def _svg_try_close(text: str, kind: str, start: int, meta, search_from: int):
    """结构已闭合则返回闭合末尾偏移，否则 None。"""
    if kind == "fence":
        token, _info, _has_line_end = meta
        # 代码正文通常没有闭栏，先跳到完整标记，再由原规则校验行首与行尾。
        candidate = text.find(token, search_from)
        if candidate < 0:
            return None
        close = re.compile(r"^" + token + r"[ \t]*$", re.M)
        end = close.search(text, candidate)
        return end.end() if end else None
    if kind == "style":
        end = _SVG_STYLE_CLOSE_RE.search(text, search_from)
        return end.end() if end else None
    return None


def _svg_search_from(text: str, kind: str, search_from: int, size: int) -> int:
    """未闭合结构的续扫起点：围栏行首 / style 当前位置 / 半 token 原地。"""
    if kind == "style":
        # 闭标签可拆在任意字符甚至 > 前的空白处。
        last = text.rfind("<", search_from)
        return last if last >= 0 else size
    if kind == "fence":
        line = max(search_from, text.rfind("\n", search_from, size) + 1)
        # 只有顶格标记才能闭栏。长 JSON / 日志一行未完时，下一包不必重新读整行。
        if line < size and text[line] not in "`~":
            return size
        return line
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
    from .card_viewers import CodeWebViewer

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

    已匹配的三字符不会被追加改写。只回看最多两个未消费字符，避免重扫整个代码块。
    """
    resume = max(previous[-1] + 3 if previous else 0, upto - 2)
    return previous + _collect_backticks(text, resume), len(text)


def _count_backticks_upto(backticks: tuple, cut: int) -> int:
    return bisect.bisect_left(backticks, cut)


# ── 段落切点 ──


def _seg_has_protocol_tag(text: str, start: int, end: int) -> bool:
    """在原文的待切区间检查开闭标记，避免复制整段。"""
    if text.find("<", start, end) < 0:
        return False
    for _name, open_tag, close_tag in _tag_pairs():
        if text.find(open_tag, start, end) >= 0 or text.find(close_tag, start, end) >= 0:
            return True
    return False


def _slice_to(
    text: str,
    base: int,
    tail_cut: int,
    svg_cut: int,
    chart_fence: tuple,
    backticks: tuple,
    fence_marker: str = "",
    fence_open_pos: int = -1,
    long_fence: bool = False,
) -> int:
    """`_v2_live_slice` 的 base=0 口径增量实现（与全量逐项等价）。

    无未闭合围栏时走快速路径：切点 = 守卫上界内最后一个 `\n\n` 之后（C 级 rfind），
    不再逐段跑 `_extract_closed_segments`。未闭合围栏前可能有稳定段时，
    仍由段扫描判定，避免在嵌套标记、协议块中切段。
    """
    size = len(text)
    if base >= size:
        return base
    if base > 0 and text[base - 1] != "\n":
        return base
    limit = min(tail_cut, svg_cut)
    if chart_fence[0] >= 0:
        limit = min(limit, chart_fence[0])
    if limit <= base:
        return base
    if fence_marker and fence_open_pos >= 0:
        # 从当前段开始的第一个围栏仍未闭合。段扫描只认顶格闭栏，围栏状态机
        # 也一定会认出它。开栏前不足一次切片时，栏内再多空行都不能产生切点。
        if 0 <= fence_open_pos - base < _live_slice_min_chars():
            before = text[base:fence_open_pos]
            if "```" not in before and "~~~" not in before:
                return base
        limit = min(limit, fence_open_pos)
    if fence_marker or long_fence or _seg_has_protocol_tag(text, base, limit):
        # 围栏/协议块在场：段级闭合判定交给全量扫描（段级 think 平衡比全文 count
        # 更严，也会检查长围栏的闭合行）。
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
