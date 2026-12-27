# -*- coding: utf-8 -*-
"""流式增量扫描（StreamScan）一致性测试（T-017 交付物）。

被测契约（T-012 设计，实现落在 plugins/qt_frontend/widgets/stream_scan.py）：
    StreamScan.initial() -> StreamScan
    StreamScan.advance(text) -> StreamScan   # text = 追加后的全文；返回态 n == len(text)
                                             # 若 len(text) < n（文本被截短）必须 raise ValueError
    StreamScan.full(text) -> StreamScan      # 全量参考实现
    字段：n / tail_cut / svg_cut / prose / slice_to / tags / fence /
         chart_fence / nl2_last / seg_end / slice_verified_upto
    CodeWebViewer._markdown_text 是 property：任何整体赋值 -> _stream_scan = None
    CodeWebViewer._append_markdown_chunk(text)：唯一推进点（内部 advance，不经 setter）

断言口径（增量必须与全量逐项相等）：
    tail_cut    == len(_tail_before_unclosed_block(text))
    svg_cut     == len(_svg_stream_prefix(text))
    prose       == CodeWebViewer._has_prose_markup(text)
    slice_to    == viewer._v2_live_slice(text)           # base=0 口径
    chart_fence == _scan_chart_fences(text)，且 chart_fence[0] == _first_unclosed_chart_fence_pos(text)

实现在 T-014 落地前本文件整体 skip；落地后自动启用。

⚠️ 前提：`CodeWebViewer._LIVE_SLICE_MIN_CHARS = 64` —— 稳定段长度不足 64 字符时
`_v2_live_slice` 返回 base（不切段），这是现网行为。凡断言 `slice_to` 具体值的用例，
文本长度必须 > 64，否则断言的是「阈值未达成」而不是切段逻辑，会在语义上误导。
不要为了让用例通过去 monkeypatch 这个常量。
"""
import os
import random
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 纯逻辑测试，不建窗口；仍按仓库惯例走 offscreen，避免误开真窗
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("plugins.qt_frontend.widgets.stream_scan", reason="T-014 尚未落地 StreamScan")

from plugins.qt_frontend.widgets.stream_scan import StreamScan  # noqa: E402

from plugins.qt_frontend.widgets.card_render_core import (  # noqa: E402
    _first_unclosed_chart_fence_pos,
    _has_unclosed_think_or_tool,
    _registered_tag_names_safe,
    _scan_chart_fences,
    _svg_stream_prefix,
    _tail_before_unclosed_block,
)
from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer  # noqa: E402

# 协议标记（注意：源码里就是无空格的 <think / </think / <tool / </tool）
T_OPEN, T_CLOSE = "<think", "</think"
TOOL_OPEN, TOOL_CLOSE = "<tool", "</tool"
GT = ">"


# ───────────────────── 公共桩与断言助手 ─────────────────────


def _viewer_stub() -> CodeWebViewer:
    """不建 QWidget 的 viewer 桩：只放 _v2_live_slice 需要的字段。"""
    v = CodeWebViewer.__new__(CodeWebViewer)
    v.__dict__["_streaming"] = True
    v.__dict__["_render_v2"] = True
    v.__dict__["_is_js_ready"] = True
    v.__dict__["_v2_live_formalized_len"] = 0
    v.__dict__["_md_text"] = ""
    v.__dict__["_stream_scan"] = None
    return v


def _assert_state_matches_full(state, text, viewer=None):
    v = viewer or _viewer_stub()
    assert state.n == len(text), f"n={state.n} != len(text)={len(text)}"
    assert state.tail_cut == len(_tail_before_unclosed_block(text)), (
        f"tail_cut={state.tail_cut} != full={len(_tail_before_unclosed_block(text))}"
    )
    assert state.svg_cut == len(_svg_stream_prefix(text)), (
        f"svg_cut={state.svg_cut} != full={len(_svg_stream_prefix(text))}"
    )
    assert state.prose == CodeWebViewer._has_prose_markup(text), "prose 与全量不一致"
    assert state.slice_to == v._v2_live_slice(text), (
        f"slice_to={state.slice_to} != full={v._v2_live_slice(text)}"
    )
    # 同时覆盖 _scan_chart_fences 与 _first_unclosed_chart_fence_pos 两处
    assert tuple(state.chart_fence) == tuple(_scan_chart_fences(text)), "chart_fence 与全量不一致"
    assert state.chart_fence[0] == _first_unclosed_chart_fence_pos(text), (
        "chart_fence[0] 与 _first_unclosed_chart_fence_pos 不一致"
    )
    assert 0 <= state.tail_cut <= len(text)
    assert 0 <= state.svg_cut <= len(text)
    assert 0 <= state.slice_to <= len(text)


def _assert_cut_safe(text, cut):
    """切点不得落在未闭合块内部（历史上渲染半截代码块的事故根因）。"""
    assert 0 <= cut <= len(text), f"cut 越界: {cut} vs {len(text)}"
    head = text[:cut]
    assert not _has_unclosed_think_or_tool(head), f"切点落在未闭合 think/tool 内: {cut}"
    assert head.count("```") % 2 == 0, f"切点落在未闭合 ``` fence 内: {cut}"
    assert head.count("~~~") % 2 == 0, f"切点落在未闭合 ~~~ fence 内: {cut}"
    assert _first_unclosed_chart_fence_pos(head) == -1, f"切点落在未闭合图表 fence 内: {cut}"


def _drive(chunks, check_every=True):
    """按分片追加推进增量状态；每步与全量比对。返回 (state, text)。"""
    text = ""
    state = StreamScan.initial()
    for i, chunk in enumerate(chunks, 1):
        text += chunk
        state = state.advance(text)
        if check_every:
            _assert_state_matches_full(state, text)
    return state, text


# ───────────────────── §4 矩阵：14 条，每条一个 test ─────────────────────


def test_case01_think_unclosed_keeps_tail_before_tag():
    """未闭合 <think>：尾块只到标签起点为止。"""
    state, text = _drive(["abc", T_OPEN + GT + "推理"])
    assert state.tail_cut == 3
    assert len(_tail_before_unclosed_block(text)) == 3


def test_case02_think_closed_then_body_becomes_stable():
    """闭合后 + 空行正文：不再截尾，且产出稳定段（正文需撑过 _LIVE_SLICE_MIN_CHARS=64）。"""
    body = "正文" * 40  # 80 字符，确保稳定段长度超过 _LIVE_SLICE_MIN_CHARS
    # 稳定段 = 首个 "\n\n" 之前的整段，必须 > _LIVE_SLICE_MIN_CHARS（64）：
    # 尾部长短不影响阈值，撑长 "abc" 才能命中「切段」而不是「阈值未达成」。
    state, text = _drive(["abc" + "x" * 50, T_OPEN + GT + "推理", T_CLOSE + GT + "\n\n" + body])
    assert state.tail_cut == len(text)
    assert state.slice_to > 3
    # 稳定段边界必须落在 "\n\n" 之后（闭合块整体已定型）
    assert state.slice_to >= text.index("\n\n") + 2
    _assert_cut_safe(text, state.slice_to)


def test_case03_tool_unclosed_keeps_tail_before_tag():
    """未闭合 <tool>：半截工具卡不得进正文。"""
    state, _ = _drive(["abc", TOOL_OPEN + GT + '{"name":'])
    assert state.tail_cut == 3


def test_case04_nested_think_tool_depth_confirmed():
    """嵌套 think/tool：内层闭合后外层仍打开 → 截点仍在外层起点。"""
    chunks = [T_OPEN + GT + "a", TOOL_OPEN + GT + "b", TOOL_CLOSE + GT, "c" + T_CLOSE + GT]
    text = ""
    state = StreamScan.initial()
    for i, chunk in enumerate(chunks, 1):
        text += chunk
        state = state.advance(text)
        _assert_state_matches_full(state, text)
        if i == 3:
            assert state.tail_cut == 0, "tool 闭合但 think 未闭合时应仍截到 0"
    assert state.tail_cut == len(text)


def test_case05_consecutive_fences_both_become_stable():
    """连续两个 fence：都要能进稳定段，不得只认第一个（总长需 > 64）。"""
    block = "```py\n" + "x=1\n" * 10 + "```"
    state, text = _drive([block, "\n\n", block.replace("x=1", "y=2"), "\n\n"])
    assert len(text) > 64
    assert state.slice_to == len(text)
    _assert_cut_safe(text, state.slice_to)


def test_case06_unclosed_fence_blocks_stable_segment():
    """未闭合 fence：slice_to 不推进；闭合且出现空行后才推进（总长需 > 64）。"""
    head = "```py\n" + "x=1\n" * 12
    s1, t1 = _drive([head + "x=1"])
    assert s1.slice_to == 0
    s2, t2 = _drive([head + "x=1", "\ny=2", "\n```", "\n\n"])
    assert len(t2) > 64
    assert s2.slice_to == len(t2)
    _assert_cut_safe(t2, s2.slice_to)


def test_case07_four_backtick_container_matches_full_semantics():
    """4 反引号容器内嵌 3 反引号：开闭规则以全量实现为准，锁「增量==全量 + 切点安全」。"""
    chunks = ["````md\n", "```py\n", "```\n", "````", "\n\n"]
    text = ""
    state = StreamScan.initial()
    for chunk in chunks:
        text += chunk
        state = state.advance(text)
        _assert_state_matches_full(state, text)
        _assert_cut_safe(text, state.slice_to)


def test_case08_fence_closed_across_blank_line():
    """fence 跨空行闭合：整段回填成稳定段，不得把 fence 内部当段落（总长需 > 64）。"""
    state, text = _drive(["```py\n" + "x=1\n" * 20, "\n\n", "y=2\n```", "\n\n"])
    assert len(text) > 64
    assert state.slice_to == len(text)
    _assert_cut_safe(text, state.slice_to)


def test_case09_chart_fence_unclosed_cuts_tail():
    """未闭合图表 fence：截点在 fence 起点（同时校验两个函数）。"""
    # 围栏必须行首："pre" 后无换行时 ``` 不算 fence（全量同样不截）。
    state, text = _drive(["pre\n", "```echarts\n{}"])
    assert state.tail_cut == 4
    assert _first_unclosed_chart_fence_pos(text) == 4
    assert _scan_chart_fences(text) == (4, True)


def test_case10_partial_svg_not_leaked():
    """半截 SVG：标记起点之后不得进正文。"""
    state, text = _drive(["abc", "<svg width='1'", "/>"])
    assert state.svg_cut <= len(text)
    _assert_state_matches_full(state, text)


def test_case11_cut_drift_across_batches():
    """切点跨批漂移：base 落在段中间时，切点仍必须落在安全边界。"""
    text = "p1\n\n" + T_OPEN + GT + "思考" + T_CLOSE + GT + "\n\n`````\ncode\n```\n\n" + "<svg width='1'/>\n\n尾"
    v = _viewer_stub()
    for base in (0, 3, 10, len(text) // 2):
        v.__dict__["_v2_live_formalized_len"] = base
        cut = v._v2_live_slice(text)
        assert base <= cut <= len(text)
        # 实现不推进时返回 base 本身（全量同样如此）；只对**本帧新推进**的切点
        # 断言安全——base 是既有状态，落在未闭合块内时不该由本函数回退。
        if cut > base:
            _assert_cut_safe(text, cut)
    # 增量态（base=0 口径）与全量一致
    state, _ = _drive(list(text))
    _assert_state_matches_full(state, text)


def test_case12_text_rewrite_invalidates_scan():
    """文本被整体改写/回退：缓存必须失效（advance 缩水要抛错）。"""
    state, _ = _drive(["abcdef"])
    with pytest.raises(ValueError):
        state.advance("abc")


@pytest.fixture
def mood_tag(monkeypatch):
    """隔离插件注册表，确保单跑时也能验证分包标签。"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    registry.register_tag_renderer("stream-test", "mood", lambda content, ctx: content)
    assert _registered_tag_names_safe() == ["mood"]
    return "mood"


def test_case13_registered_tag_unclosed(mood_tag):
    """注册 tag（如 <mood>）未闭合：与 think 同规则截尾。"""
    tag = mood_tag
    state, text = _drive(["abc", f"<{tag}" + GT + "内容"])
    assert state.tail_cut == 3
    _assert_state_matches_full(state, text)


def test_case14_sparse_blank_lines_no_stable_segment():
    """稀疏空行（长段落）：slice_to 保持 0，正文不得重复产出。"""
    text = ""
    state = StreamScan.initial()
    for i in range(5):
        text += "，".join(["很长的一段中文正文"] * 40) + f"（第{i}批）"
        state = state.advance(text)
        _assert_state_matches_full(state, text)
        assert state.slice_to == 0
        assert state.tail_cut == len(text)


def test_property_setter_invalidates_scan():
    """整体赋值 _markdown_text → _stream_scan 必须为 None（T-014 硬要求）。"""
    v = _viewer_stub()
    v._append_markdown_chunk("abc")
    assert v._stream_scan is not None
    v._markdown_text = "abcd"          # 整体赋值（跨对象写也走同一 setter）
    assert v._stream_scan is None
    v._markdown_text = "ab"            # 回退到更短文本同样失效
    assert v._stream_scan is None


def test_append_chunk_advances_scan():
    """唯一推进点：_append_markdown_chunk 后 n 必须等于全文长度。"""
    v = _viewer_stub()
    for chunk in ("aa", T_OPEN + GT, "思考", T_CLOSE + GT, "\n\n正文"):
        v._append_markdown_chunk(chunk)
        assert v._stream_scan is not None
        assert v._stream_scan.n == len(v._markdown_text)
        _assert_state_matches_full(v._stream_scan, v._markdown_text, viewer=v)


# ───────────────────── §1 纯函数级随机一致性 ─────────────────────

_CORPUS_PIECES = (
    "普通中文段落，用来撑长度。",
    "，".join(["细节描述"] * 12),
    "\n\n",
    "**粗体** 与 `行内代码` 与 [链接](https://example.invalid)",
    "- 列表项一\n- 列表项二\n",
    "1. 有序一\n2. 有序二\n",
    "   四空格缩进代码\n",
    "| a | b |\n| - | - |\n",
    T_OPEN + GT,
    T_CLOSE + GT,
    TOOL_OPEN + GT + '{"name": "x"}',
    TOOL_CLOSE + GT,
    "```py\nx = 1\n",
    "```\n",
    "~~~\nplain\n~~~\n",
    "```echarts\n{\"series\": []}",
    "```mermaid\ngraph TD;\n",
    "<svg width='10' height='10'>",
    "</svg>",
    "<style>.a{color:red}</style>",
)


def _random_corpus(rnd: random.Random) -> str:
    """构造 2~3KB、含随机标记组合的语料（允许标记被硬切断，正好覆盖半截 token）。"""
    buf = []
    total = 0
    while total < 2048:
        piece = rnd.choice(_CORPUS_PIECES)
        buf.append(piece)
        total += len(piece)
    text = "".join(buf)
    limit = min(len(text), 3072)
    cut = rnd.randint(2048, limit) if limit > 2048 else limit
    return text[:cut]


def _random_chunks(rnd: random.Random, text: str):
    chunks = []
    i = 0
    while i < len(text):
        step = rnd.randint(1, 120)
        chunks.append(text[i : i + step])
        i += step
    assert "".join(chunks) == text
    return chunks


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4])
def test_randomized_incremental_matches_full(seed):
    """随机构造 2~3KB 语料 + 随机分片追加，每步增量结果必须与全量逐项一致。

    这条覆盖 think/tool/fence/chart/svg/prose 标记的随机组合与随机切断，
    是缓存层最有效的一道防线（挡「只在完整 token 上推进」这类 bug）。
    """
    rnd = random.Random(seed)
    text = _random_corpus(rnd)
    assert 2048 <= len(text) <= 3072, f"语料长度越界: {len(text)}"
    chunks = _random_chunks(rnd, text)

    state = StreamScan.initial()
    buf = ""
    for idx, chunk in enumerate(chunks, 1):
        buf += chunk
        state = state.advance(buf)
        try:
            _assert_state_matches_full(state, buf)
        except AssertionError as exc:  # 带上首个失败批次的定位信息
            raise AssertionError(f"seed={seed} 第 {idx} 批（累计 {len(buf)} 字符）不一致: {exc}") from exc

    # 终态再与全量参考实现对齐一次（防止中途巧合通过）
    ref = StreamScan.full(text)
    assert state.n == ref.n
    assert state.tail_cut == ref.tail_cut
    assert state.svg_cut == ref.svg_cut
    assert state.prose == ref.prose
    assert state.slice_to == ref.slice_to
    assert tuple(state.chart_fence) == tuple(ref.chart_fence)
    _assert_cut_safe(text, state.slice_to)


# ───────────────────── §4 跨批切断 ─────────────────────


def test_token_split_across_batches():
    """token 被切断（<thi + nk>）：跨批拼出的 <think 必须被识别为未闭合。"""
    text = ""
    state = StreamScan.initial()
    chunks = ["<thi", "nk", GT, "推理", "</thi", "nk" + GT]
    for i, chunk in enumerate(chunks, 1):
        text += chunk
        state = state.advance(text)
        _assert_state_matches_full(state, text)
        if i in (1, 2):
            # "<thi" / "<think"：缺 "" 时全量只命中尾部半截标签正则（不截尾），
            # 真正截断要等 "" 到位形成完整 `<think>`。
            assert state.tail_cut == len(text)
        if i in (3, 4, 5):   # `<think>` 完整后 → 截到 0
            assert state.tail_cut == 0, f"第 {i} 批未识别跨批 <think>"
    # 收尾标签同样跨批拼出后，必须解除截尾
    assert state.tail_cut == len(text)


def test_fence_partial_line_across_batches():
    """fence 行尾不完整：未换行的半行不得入状态；补行后状态推进正确（总长需 > 64）。"""
    text = ""
    state = StreamScan.initial()
    chunks = ["```py\n" + "x=1\n" * 12, "x=1", "\ny=2", "\n```", "\n\n"]
    for i, chunk in enumerate(chunks, 1):
        text += chunk
        state = state.advance(text)
        _assert_state_matches_full(state, text)
        if i == 2:
            # 半行 "x=1" 未以换行结束：fence 仍视为未闭合，不得产出稳定段
            assert state.slice_to == 0
        if i == 4:
            # fence 已闭合但还没有空行边界 → 仍不产出稳定段
            assert state.slice_to == 0
    assert len(text) > 64
    assert state.slice_to == len(text), "补上空行后整段 fence 应成为稳定段"
    _assert_cut_safe(text, state.slice_to)


# ───────────────────── §5 T-026 四个洞的回归 ─────────────────────


def test_registered_tag_split_across_batches(mood_tag):
    """注册 tag 跨三批（"<mo" + "od" + ">x"）：前批不截，成形后截到 tag 起点。"""
    tag = mood_tag
    chunks = [f"abc<{tag[:2]}", tag[2:], ">x", f"</{tag}>"]
    text = ""
    state = StreamScan.initial()
    for i, chunk in enumerate(chunks, 1):
        text += chunk
        state = state.advance(text)
        _assert_state_matches_full(state, text)
        if i <= 2:
            assert state.tail_cut == len(text), f"第 {i} 批 tag 未成形，不应截尾"
        if i == 3:
            assert state.tail_cut == 3, "tag 完整后必须截到起点"
    assert state.tail_cut == len(text)


def test_fence_open_before_anchor_sixty_lines():
    """fence 在上一帧 anchor 之前打开、跨 60 行追加：全程 slice_to==0，闭合后追平。"""
    chunks = ["```py\nA\n", "B" * 2000 + "\n", "```\n\n"]
    text = ""
    state = StreamScan.initial()
    for i, chunk in enumerate(chunks, 1):
        text += chunk
        state = state.advance(text)
        _assert_state_matches_full(state, text)
        if i <= 2:
            assert state.slice_to == 0, f"第 {i} 批 fence 未闭合，不得切段"
    assert state.slice_to == len(text)
    _assert_cut_safe(text, state.slice_to)


def test_four_backtick_with_blank_line_inside():
    """4 反引号 + 内层 3 反引号 + 空行：末批追平且切点安全。"""
    # 容器内先垫 70 字符：稳定前缀要 > _LIVE_SLICE_MIN_CHARS(64) 才会真正切段。
    chunks = ["````md\n" + "y" * 70 + "\n", "```py\nx\n", "```\n", "\n````", "\n\n"]
    text = ""
    state = StreamScan.initial()
    for chunk in chunks:
        text += chunk
        state = state.advance(text)
        _assert_state_matches_full(state, text)
        _assert_cut_safe(text, state.slice_to)
    assert state.slice_to == len(text)


def test_rewrite_shorter_then_append_keeps_full():
    """整体赋值缩水（100→80）后再追加 30：状态等于 full(110)，全程不抛。"""
    v = _viewer_stub()
    v._append_markdown_chunk("x" * 100)
    v._markdown_text = v._markdown_text[:80]
    assert v._stream_scan is None
    v._append_markdown_chunk("y" * 30)
    text = "x" * 80 + "y" * 30
    assert v._markdown_text == text
    state = v._stream_scan
    assert state is not None and state.n == len(text)
    ref = StreamScan.full(text)
    assert (state.tail_cut, state.svg_cut, state.prose, state.slice_to) == (
        ref.tail_cut,
        ref.svg_cut,
        ref.prose,
        ref.slice_to,
    )
    _assert_state_matches_full(state, text)


def test_chart_fence_open_before_anchor_three_batches():
    """chart fence 开在上一帧 anchor 之前，跨三批闭合：中途 slice_to==0，末批全干净。"""
    chunks = ["```echarts\n{", "\n}\n", "```\n\n"]
    text = ""
    state = StreamScan.initial()
    for i, chunk in enumerate(chunks, 1):
        text += chunk
        state = state.advance(text)
        _assert_state_matches_full(state, text)
        if i <= 2:
            assert state.slice_to == 0
    assert state.chart_fence[0] == -1
    assert state.tail_cut == len(text)

def test_full_handles_unclosed_tilde_fence():
    """full() 直测：未闭合 ~~~ 围栏（非渲染语言）+ 围栏内空行，切点不得越过围栏起点。"""
    text = "pre\n\n~~~\nA\n\nB\nC"
    state = StreamScan.full(text)
    _assert_state_matches_full(state, text)
    assert state.chart_fence == (-1, True), "~~~ 未闭合应记为 inside"
    assert state.slice_to <= text.index("~~~"), "切点越过未闭合 ~~~ 围栏"
    _assert_cut_safe(text, state.slice_to)


def test_full_initializes_state_machines():
    """full() 后四个状态机已初始化：下一帧 advance 只扫新增，不重头全量。"""
    text = "abc" * 40 + "\n\n" + "```py\nx = 1\n```\n\n" + "<think>ok</think>"
    state = StreamScan.full(text)
    assert state.fence_line_pos > 0
    assert state.tag_upto > 0
    assert state.backtick_upto == len(text)
    nxt = state.advance(text + "tail")
    assert nxt.n == len(text) + 4
    assert nxt.scanned - state.scanned < len(text), "增量帧不应重扫全文"

def test_full_unclosed_tilde_fence_with_blank_line_inside():
    """full() 直测：未闭合 ~~~ + 围栏内空行，slice_to 必须停在围栏起点之前。"""
    text = "~~~\ncode\n\nmore\n"
    state = StreamScan.full(text)
    assert state.chart_fence == (-1, True)
    assert state.slice_to == 0, "切点越过未闭合 ~~~ 围栏"
    _assert_state_matches_full(state, text)


def test_backticks_greedy_non_overlapping_matches_count():
    """```` + ` 逐批追加：backticks 必须与从 0 扫的非重叠口径逐项相等。"""
    from plugins.qt_frontend.widgets.stream_scan import _collect_backticks

    text = ""
    state = StreamScan.initial()
    for chunk in ("````", "`"):
        text += chunk
        state = state.advance(text)
        assert state.backticks == _collect_backticks(text, 0), (
            f"{text!r}: {state.backticks} != {_collect_backticks(text, 0)}"
        )
        _assert_state_matches_full(state, text)

def test_long_fence_cross_batch():
    """4 连反引号跨批（"```" + "`"）：long_fence 位必须置位。"""
    s = StreamScan.full("```")
    assert s.long_fence is False
    assert s.advance("````").long_fence is True


def test_first_line_markup_on_first_frame():
    """首帧 start==0 也要判行首标记（有序/无序列表）。"""
    assert StreamScan.full("1. 列表首行").prose is True
    assert StreamScan.full("- 项").prose is True


@pytest.mark.parametrize(
    "chunks",
    [
        ["前文\n   ``", "`svg\n", "<svg/>\n```", "still open", "\n```  ", "\n\n后文"],
        ["前文\n  ~~", "~svg\n<svg/>\n~~~\t", "\n<sv", "g>", "</svg>"],
        ["正文\n```py\nx\n```\n", "a\n", "<svg>\n", "<svg/>\n</svg>"],
        ["正文\n   <st", "yl", "e>\n", "</style>\n<svg/>", "\n末尾"],
    ],
)
def test_svg_resume_keeps_partial_markers_and_tentative_close(chunks):
    state = StreamScan.initial()
    text = ""
    for chunk in chunks:
        text += chunk
        state = state.advance(text)
        assert state.svg_cut == len(_svg_stream_prefix(text))
        assert state.backticks == StreamScan.full(text).backticks


def test_confirmed_fences_are_not_scanned_again(monkeypatch):
    from plugins.qt_frontend.widgets import card_render_core as core

    original = core._SVG_STREAM_MARK
    scanned = []

    class RecordSearch:
        def search(self, text, pos=0):
            match = original.search(text, pos)
            scanned.append((match.end() if match else len(text)) - pos)
            return match

    monkeypatch.setattr(core, "_SVG_STREAM_MARK", RecordSearch())
    state = StreamScan.initial()
    text = ""
    for i in range(100):
        text += f"说明 {i}\n```python\nprint({i})\n```\n\n"
        state = state.advance(text)
        assert state.svg_cut == len(text)
    assert sum(scanned) < len(text) * 2


def test_long_text_has_no_candidate_for_reslicing(monkeypatch):
    from plugins.qt_frontend.widgets import stream_scan

    calls = []
    original = stream_scan._slice_to

    def trace(*args):
        calls.append(len(args[0]))
        return original(*args)

    monkeypatch.setattr(stream_scan, "_slice_to", trace)
    state = StreamScan.initial()
    text = ""
    for _ in range(60):
        text += "原文内容" * 60
        state = state.advance(text)
        assert state.slice_to == 0
    assert not calls
    state = state.advance(text + "\n")
    state = state.advance(text + "\n\n")
    assert state.slice_to == len(text) + 2
    assert calls == [len(text) + 2]


@pytest.mark.parametrize("marker", ["```", "~~~~", "````"])
@pytest.mark.parametrize("prefix", ["", "示例\n\n", "说明" * 31 + "\n\n"])
def test_open_code_paragraphs_preserve_slice_boundary(monkeypatch, marker, prefix):
    from plugins.qt_frontend.widgets import card_render_core as core

    calls = []
    extract = core._extract_closed_segments

    def count(source):
        calls.append(len(source))
        return extract(source)

    monkeypatch.setattr(core, "_extract_closed_segments", count)
    state = StreamScan.initial()
    text = prefix + marker + "python\n"
    for _ in range(12):
        text += "value = 1\n\n# 注释\n\n"
        state = state.advance(text)
        _assert_state_matches_full(state, text)
    # 开栏前有足够长的完整段时允许先提取一次，以后不再重扫栏内的空行。
    assert len(calls) <= 1
    text += marker + "\n\n"
    state = state.advance(text)
    _assert_state_matches_full(state, text)
    assert state.slice_to == len(text)
