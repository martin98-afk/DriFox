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
- `prose`：保留可续写的行首标记，用 `_has_prose_markup` 的同一份正则；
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
from functools import lru_cache, partial

__all__ = ["StreamScan"]

_INDENT = re.compile(r"[^\S\n]*")
# 已确定是普通正文的一行，只有换行或 _has_prose_markup 的行内字符才能改变判定。
_PROSE_BREAK = re.compile("[" + re.escape("`~*#<>[]_|$\\&\n") + "]")


def _core():
    """延迟取 card_render_core 的扫描函数：避免模块级循环导入。"""
    from . import card_render_core as core

    return core


def _live_slice_min_chars() -> int:
    from .card_viewers import CodeWebViewer

    return int(CodeWebViewer._LIVE_SLICE_MIN_CHARS)


@lru_cache(maxsize=8)
def _tag_pairs(names: tuple) -> tuple:
    """只缓存标签名对应的文本，不持有注册表或插件。"""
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
        seg_end: 围栏外最后一个非空段的末尾，正式切片前还要检查协议标签。
        segment_marker: 段落扫描只允许顶格闭栏，图表扫描还接受与开栏相同的缩进。
        prose_prefix: 尚可续写成列表的行首记号，最多三个字符。
        slice_verified_upto: 已验证稳定的切片上界（与 slice_to 同步推进）。
        fence_marker: 内部量——围栏状态机当前 marker（空 = 不在围栏内）。
        fence_open_pos: 内部量——当前围栏的开栏偏移（-1 = 无）。
        fence_lang: 内部量——当前围栏的原始语言标记。
        chart_pos: 内部量——当前未闭合渲染型围栏起点（-1 = 无）。
        fence_line_pos: 内部量——围栏状态机已处理到的行边界。
        tag_states: 内部量——`((tag, depth, first_open), ...)`。
        tag_upto: 内部量——标签状态机已处理到的位置。
        last_markup: 最后一个 `<` 的绝对位置。段末半截标签也要交给段落检查。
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
    segment_marker: str = ""
    prose_prefix: str = ""
    last_markup: int = -1
    blocked_end: int = 0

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

        # 每次推进取一次当前模块和标签表，热更新后下一批仍会读取新注册。
        core = _core()
        names = ("think", "tool") + tuple(core._registered_tag_names_safe())
        pairs = _tag_pairs(names)
        # ① 已确认的完整行和尾行预览共用一次遍历。只为当前打开的围栏查询插件。
        nl2 = text.rfind("\n\n", max(0, self.n - 1))
        line_pos, marker, open_pos, lang, segment_marker, seg_end, fence, out_chart = _advance_fences(
            core, text, self, nl2
        )

        # ② 标签状态机：注册表变化时整表重建（罕见，一次性 O(n)）。
        states = self.tag_states
        tag_pos = self.tag_upto
        blocked_end = self.blocked_end
        # 固定的 think / tool 两项不会变化。仅在存在插件标签时核对名称。
        if len(states) != len(names) or (len(names) > 2 and tuple(state[0] for state in states) != names):
            states = tuple((name, 0, 0, -1, -1, -1) for name, _o, _c in pairs)
            tag_pos = blocked_end = 0
        tag_from = tag_pos
        tag_pos, states, last_markup = _advance_tags(text, tag_pos, states, pairs)
        if last_markup < 0:
            last_markup = self.last_markup
        tags = (
            self.tags
            if states is self.tag_states
            else tuple(
                name
                for (name, delta, _d, _f, last_open, last_close) in states
                if _count_unclosed(name, delta, last_open, last_close)
            )
        )

        chart_fence = (out_chart, bool(fence[0]))
        # 早退口径必须与 `_has_unclosed_think_or_tool` 一致：think/tool 用「开闭计数差」，
        # 注册 tag 用「最后 open 之后没有 close」+ 尾部半截标签正则。只看深度会让
        # 「开启数 == 闭合数但深度 > 0」的文本（嵌套错位）在本侧截尾、全量不截。
        if tags or out_chart >= 0 or _partial_tag_tail(core, text):
            tag_open = (first for (_n, _delta, depth, first, _lo, _lc) in states if depth > 0 and first >= 0)
            tail_cut = min(size, out_chart if out_chart >= 0 else size, *tag_open)
        else:
            tail_cut = size
        svg_cut, svg_pending, svg_anchor = _advance_svg(text, self.svg_pending, self.svg_anchor, core)

        # ④ 可能跨包的列表编号、缩进可以用有界的等价行首表示。
        prose, prose_prefix = (True, "") if self.prose else _advance_prose(text, self.n, self.prose_prefix)

        # ⑤ ``` 位置（非重叠计数，供切片奇偶校验）。
        backticks, backtick_upto = _advance_backticks(text, self.backtick_upto, self.backticks)

        # ⑥ 段落切点：从上一帧切点起算（未闭合块会停在那里，不越过）。
        # 回退 3 字符：4 连反引号/波浪可能跨批（"```" + "`"），只看新增段会漏。
        _lf_from = max(0, self.n - 3)
        long_fence = self.long_fence or text.find("````", _lf_from) >= 0 or text.find("~~~~", _lf_from) >= 0
        nl2_last = nl2 if nl2 >= 0 else self.nl2_last
        slice_to = self.slice_to
        slice_from = max(0, self.n - 1)
        if seg_end > slice_to:
            limit = min(tail_cut, svg_cut)
            if limit < blocked_end:
                blocked_end = 0
            minimum = _live_slice_min_chars()
            if not blocked_end and min(seg_end, limit) - slice_to >= minimum:
                # 段落末尾即使只有半截标签也要复核，纯正文与普通代码无需回读。
                rescan = seg_end > limit or last_markup >= slice_to
                if rescan:
                    slice_from = slice_to
                    if last_markup < seg_end:
                        limit = min(limit, seg_end)
                slice_to, blocked_end = _slice_to(text, slice_to, seg_end, limit, backticks, rescan, minimum)

        # ⑦ 本帧实际扫描量（埋点）：各状态机推进起点里最靠前的那个到末尾。
        _svg_from = self.svg_pending[3] if self.svg_pending else self.svg_anchor
        _scanned = size - min(self.fence_line_pos, tag_from, _svg_from, slice_from)

        # 已提供全部字段，直接构造可省去每批遍历字段的开销。子类仍保留自己的额外状态。
        build = StreamScan if type(self) is StreamScan else partial(replace, self)
        return build(
            n=size,
            tail_cut=tail_cut,
            svg_cut=svg_cut,
            prose=prose,
            slice_to=slice_to,
            fence=fence,
            chart_fence=chart_fence,
            nl2_last=nl2_last,
            seg_end=seg_end,
            segment_marker=segment_marker,
            prose_prefix=prose_prefix,
            slice_verified_upto=max(self.slice_verified_upto, slice_to),
            fence_marker=marker,
            fence_open_pos=open_pos,
            tags=tags,
            fence_lang=lang,
            chart_pos=out_chart,
            fence_line_pos=line_pos,
            tag_states=states,
            tag_upto=tag_pos,
            last_markup=last_markup,
            blocked_end=blocked_end,
            svg_pending=svg_pending,
            svg_anchor=svg_anchor,
            backtick_upto=backtick_upto,
            backticks=backticks,
            scanned=self.scanned + max(0, _scanned),
            long_fence=long_fence,
        )


# ── 围栏状态机（复刻 `_scan_chart_fences` 的行级语义）──


def _last_boundary(text: str, first: int, mark: int, previous: int) -> int:
    """只认非空段后的第一对换行。跨包的空行只回看前一包的最后一字。"""
    if mark < first:
        return previous
    while mark > first and text[mark - 1] == "\n":
        mark -= 1
    return mark + 2 if mark and text[mark - 1] != "\n" else previous


def _advance_fences(core, text: str, state: StreamScan, nl2: int) -> tuple:
    """沿用图表与段落各自的闭栏缩进规则。记录栏外空行，栏内空行无需逐个检查。"""
    marker, opening, lang = state.fence_marker, state.fence_open_pos, state.fence_lang
    segment, seg_end = state.segment_marker, state.seg_end
    after = max(0, state.n - 1)
    resume = max(state.fence_line_pos, len(text) - 2)
    committed = None
    for line_start, start, end in core._fence_line_marks(text, state.fence_line_pos):
        if line_start != start and not _INDENT.fullmatch(text, line_start, start):
            # 行内标记不会因追加变成开栏，无需每次重读整行。
            if end < 0:
                resume = len(text)
            continue
        if end < 0:
            # 未换行前标记和语言仍可能增长。只预览图表状态，下一批从标记处复核。
            committed = marker, opening, lang
            resume = start
        line = text[start : end if end >= 0 else None].rstrip()
        if end < 0 and marker and segment and not (marker.startswith(line) or segment.startswith(line)):
            # 候选行已经超出闭栏标记，后续追加无法再将其变为闭栏。
            resume = len(text)
            break
        if not marker or not segment:
            bare = core._FENCE_MARKER_RE.match(line)
            assert bare is not None  # _fence_line_marks 已确认存在标记。
            current = bare.group()
        else:
            current = ""
        if not marker:
            match = core._CHART_FENCE_OPEN_RE.match(line)
            marker, opening, lang = current, start, match.group(2) if match else ""
        elif line == marker and core._matches_fence_indent(text, opening, line_start, start):
            marker, opening, lang = "", -1, ""
        if end < 0:
            break
        if not segment:
            seg_end = _last_boundary(text, after, text.rfind("\n\n", after, start), seg_end)
            segment = current
        elif line_start == start and line == segment:
            segment = ""
            after = end
    if not segment and nl2 >= 0:
        seg_end = _last_boundary(text, after, nl2, seg_end)
    chart = opening if lang and core._is_render_fence_lang(lang) else -1
    fence = marker, opening
    if committed is not None:
        marker, opening, lang = committed
    return resume, marker, opening, lang, segment, seg_end, fence, chart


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
    """只对完整协议标记推进状态，返回 `(新位置, 新状态, 最后一个标记位置)`。

    每项为 `(name, delta, depth, first_open, last_open, last_close)`：
    - `delta`：开标签次数 − 闭标签次数（全量 `count` 口径，think/tool 早退用）；
    - `depth` / `first_open`：`_last_unpaired_open_pos` 的深度与最外层未闭合开标签；
    - `last_open` / `last_close`：注册 tag 的「最后 open 之后有无 close」判据。
    """
    size = len(text)
    last = text.rfind("<", pos)
    if last < 0:
        return size, states, last
    upto = _safe_tag_upto(text, last, size, pairs)
    if upto <= pos:
        return pos, states, last
    pattern, tokens = _tag_matcher(pairs)
    data = list(states)
    for match in pattern.finditer(text, pos, upto):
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
    return upto, tuple(data), last


def _count_unclosed(name: str, delta: int, last_open: int, last_close: int) -> bool:
    """`_has_unclosed_think_or_tool` 的单标签口径（think/tool 与注册 tag 不同）。"""
    if name in ("think", "tool"):
        return delta > 0
    return last_open >= 0 and last_close < last_open


def _partial_tag_tail(core, text: str) -> bool:
    """尾部半截协议标签，与完整扫描采用相同的窗口。"""
    start = max(0, len(text) - core._PARTIAL_TAG_TAIL_WINDOW)
    return core._PARTIAL_TAG_TAIL_RE.search(text, start) is not None


def _safe_tag_upto(text: str, i: int, size: int, pairs: tuple) -> int:
    """可安全推进到的位置：最后一个 `<` 若是某标签的真前缀则原地保留。"""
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

# 已匹配的半截标签由 pending 保留。尚未匹配的围栏最多有 3 个缩进空格和 2 个标记。
_SVG_OVERLAP = 5


def _advance_svg(text: str, pending: tuple, anchor: int, core=None) -> tuple:
    """返回可显示的末尾、尚未闭合的结构和下次可直接跳过的前缀长度。

    保留原文绝对位置以维持行首语义。已确认的闭合标签不需复读，
    仍可能因后续字符改变的闭栏和残缺属性则保留开头供下帧复核。
    """
    if core is None:
        core = _core()
    size = len(text)
    pos = anchor
    if pending and (pending[0] == "partial" or (pending[0] == "fence" and not pending[2][2])):
        # 标记或语言尚未收全。确认首行后不再重读开栏。
        pos = pending[1]
        pending = ()
    if not pending and text.find("<", pos) < 0 and text.find("```", pos) < 0 and text.find("~~~", pos) < 0:
        return size, (), max(pos, size - _SVG_OVERLAP)

    while True:
        if pending:
            kind, start, meta, search_from = pending
            pending = ()
        else:
            match = core._SVG_STREAM_MARK.search(text, pos)
            if match is None:
                return size, (), max(pos, size - _SVG_OVERLAP)
            token = match.group().lstrip().lower()
            start = match.start()
            if token[0] in "`~":
                line_end = text.find("\n", match.end())
                info = text[match.end() : line_end if line_end >= 0 else size].strip().lower()
                kind, meta = "fence", (token, info, line_end >= 0)
                search_from = line_end + 1 if line_end >= 0 else size
            elif match.end() == size:
                # <svg 和 <style 后续可能接普通标识符，见到分隔符后再确认。
                return start, ("partial", start, None, start), start
            elif token == "<style":
                kind, meta, search_from = "style", None, match.end()
            elif token == "<svg":
                kind, meta, search_from = "svg", core._SVG_BODY_INITIAL, start
            else:
                return start, ("partial", start, None, start), start

        if kind == "svg":
            assert meta is not None
            end, meta, resume = core._advance_svg_body(text, meta, search_from)
            if end is None:
                if not meta:
                    return len(core._svg_stream_prefix(text)), (), start
                return start, ("svg", start, meta, resume), start
            pos = end
        elif kind == "style":
            close = _SVG_STYLE_CLOSE_RE.search(text, search_from)
            if close is None:
                # 闭标签可拆在任意字符甚至 > 前的空白处。
                last = text.rfind("<", search_from)
                resume = last if last >= 0 else size
                return start, ("style", start, None, resume), start
            pos = close.end()
        else:
            assert kind == "fence" and meta is not None
            token, info, complete = meta
            assert isinstance(token, str) and isinstance(info, str)
            candidate = text.find(token, search_from)
            close = re.compile(r"^" + token + r"[ \t]*$", re.M).search(text, candidate) if candidate >= 0 else None
            if close is not None:
                pos = close.end()
                if pos == size:
                    # 包尾闭栏暂时可见，若下批继续写同一行，只复核该行。
                    return size, ("fence", start, meta, close.start()), start
                continue
            # 只有顶格、未写完的闭栏才需保留。超长代码行不必回读。
            line = max(search_from, text.rfind("\n", search_from) + 1)
            resume = line if 0 < size - line < len(token) and token.startswith(text[line:]) else size
            cut = start if info == "svg" or (not complete and "svg".startswith(info)) else size
            return cut, ("fence", start, meta, resume), start


# ── prose ──


def _advance_prose(text: str, previous: int, prefix: str) -> tuple[bool, str]:
    """按行首正则保留可续写部分。任意长数字等价于一个数字，普通正文阻止伪行首。"""
    if prefix == "x" and _PROSE_BREAK.search(text, previous) is None:
        return False, "x"
    from .card_viewers import CodeWebViewer

    chunk = prefix + text[previous:]
    if CodeWebViewer._has_prose_markup(chunk):
        return True, ""
    line = chunk[chunk.rfind("\n") + 1 :]
    head = line.lstrip()
    if not head:
        # 出现四个连续空格时已命中缩进标记，最多只剩三个待确认的空格。
        return False, line[len(line.rstrip(" ")) :]
    if head.isdecimal():
        return False, "1"
    if head.endswith((".", ")")) and head[:-1].isdecimal():
        return False, "1."
    return False, "x"


# ── ``` 位置 ──


def _collect_backticks(text: str, pos: int) -> tuple:
    i = text.find("```", pos)
    if i < 0:
        return ()
    out = []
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


def _slice_to(
    text: str, base: int, cut: int, limit: int, backticks: tuple, rescan: bool, minimum: int
) -> tuple[int, int]:
    """只检查栏外候选段。协议标签仍交给段级配对，未闭合图表不能进入稳定段。"""
    if base and text[base - 1] != "\n":
        return base, 0
    if rescan:
        if text.find("\n\n", base + max(0, minimum - 2), limit) < 0:
            return base, 0
        try:
            stable_len, _segs = _core()._extract_closed_segments(text[base:limit])
        except Exception:  # noqa: BLE001 - 与全量实现同口径：扫描失败退回 base
            return base, 0
        if stable_len < minimum:
            # 完整段落内有跨空行的协议块时，后加的正文不可能改写已有空行前的配对。
            # 只记住已检查至切点且没有产出任何段的结果，不记短段或临时截尾。
            return base, cut if not stable_len and limit == cut else 0
        cut = base + stable_len
    return (base if _count_backticks_upto(backticks, cut) % 2 else cut), 0
