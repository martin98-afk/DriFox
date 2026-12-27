# -*- coding: utf-8 -*-
"""活动 text 块「拆段渲染」契约测试。

背景：流式期间每个 chunk 批次都会重渲染活动块。整块渲染时文本每批变化 →
key 变化 → 已定型前缀跟着重跑一遍 markdown 解析（实测 96k 纯段落末批
128ms、2400 批累计 61s，O(n²)）。``render_blocks`` 于是把活动 text 块按空行
拆成「稳定段 + 活动尾」，稳定段进 BlockCache 复用。

本文件锁定三条契约：
1. **等价**：拆段产物的可见文本与整块全量渲染一致；
2. **增量**：稳定段必须命中缓存（否则 O(n²) 原样回来）；
3. **回退**：插件 tag / inline SVG / 渲染型 fence 依赖整段上下文，必须整块渲染。

不需要 QApplication：本层是纯字符串计算。
"""

from __future__ import annotations

import time

from plugins.qt_frontend.widgets.render import BlockCache, RenderCtx, render_message, visible_text

PARA = (
    "这是一段模拟大语言模型输出的中文正文，句子以句号分隔，段落之间留有空行以触发自然边界全量渲染。"
    "流式渲染管线会在软边界处合并派发渲染任务，在自然边界处立即刷新。"
    "**重点**：行内格式（加粗、`代码`、链接）在同一段内不影响切分。\n\n"
)
FENCE_PY = "```python\ndef f(x):\n    return x + 1\n```\n\n"
LIST = "- 第一项说明文字\n- 第二项说明文字\n\n"
ORDERED = "1. 第一步：读取配置\n2. 第二步：解析参数\n\n"
QUOTE = "> 引用一段说明文字，跨行时仍然属于同一个引用块。\n\n"


def _render(text: str, streaming: bool, cache=None) -> str:
    ctx = RenderCtx(streaming=streaming, compact=False)
    msg = render_message([{"type": "text", "text": text}], ctx, cache=cache)
    return "".join(it.html for it in msg.content if it.html)


def _content_blocks(text: str, cache=None) -> list:
    ctx = RenderCtx(streaming=True, compact=False)
    msg = render_message([{"type": "text", "text": text}], ctx, cache=cache)
    return list(msg.content)


# ── 1. 等价性 ──────────────────────────────────────────────
EQUIV_CASES = {
    "纯段落": PARA * 60,
    "段落+列表": PARA * 40 + LIST + PARA * 40,
    "段落+有序列表": PARA * 40 + ORDERED + PARA * 40,
    "段落+引用": PARA * 40 + QUOTE + PARA * 40,
    "段落+代码块": PARA * 40 + FENCE_PY + PARA * 40,
    "多形态混合": (PARA + LIST + FENCE_PY + ORDERED + QUOTE) * 20,
    "列表跨空行": "- 第一项\n\n- 第二项\n\n- 第三项\n\n" + PARA * 30,
}


def test_split_equals_full_render():
    """拆段渲染的可见文本必须与整块全量渲染一致。"""
    for name, text in EQUIV_CASES.items():
        stream = _render(text, streaming=True)
        full = _render(text, streaming=False)
        assert visible_text(stream) == visible_text(full), f"{name}: 拆段与全量可见文本不一致"


def test_list_across_blank_line_stays_single_list():
    """跨空行的列表项必须合并成同一个 <ul>（拆成两个会间距翻倍）。"""
    text = "- 第一项\n\n- 第二项\n\n- 第三项\n\n" + PARA * 30
    html = "".join(it.html for it in _content_blocks(text))
    assert html.count("<ul>") == 1, "列表被拆成了多个 <ul>"


# ── 2. 增量（防 O(n²) 回归）────────────────────────────────
def test_long_paragraph_stream_hits_cache():
    """96k 纯段落流式：稳定段必须命中缓存，末批不得退回整块全量渲染。"""
    text = PARA * (96000 // len(PARA) + 1)
    text = text[:96000]
    cache = BlockCache()
    last_cost = 0.0
    for off in range(0, len(text), 40):
        buf = text[: off + 40]
        t0 = time.perf_counter()
        _content_blocks(buf, cache=cache)
        last_cost = (time.perf_counter() - t0) * 1000
    assert cache.hits > 500, f"稳定段未命中缓存（hits={cache.hits}），拆段没生效"
    # 整块渲染 96k 末批实测 ~128ms；拆段后 ~5ms。门槛留足 CI 抖动余量。
    assert last_cost < 100, f"末批耗时 {last_cost:.1f}ms，疑似退回整块全量渲染"


# ── 3. 特殊内容回退整块 ───────────────────────────────────
def test_special_content_renders_as_single_block():
    """插件 tag / inline SVG / 渲染型 fence 依赖整段上下文，不得拆段。"""
    svg = '<svg viewBox="0 0 10 10"><rect width="10" height="10"/></svg>\n\n'
    cases = {
        "插件tag": PARA * 40 + "<ask>要不要继续？</ask>\n\n" + PARA * 40,
        "inline-svg": PARA * 40 + svg + PARA * 40,
        "渲染型fence": PARA * 40 + "```echarts\n{\"series\": []}\n```\n\n" + PARA * 40,
    }
    for name, text in cases.items():
        blocks = _content_blocks(text)
        assert len(blocks) == 1, f"{name}: 期望整块渲染，实际拆成 {len(blocks)} 块"


def test_short_text_not_split():
    """短文本不拆：拆了只增加节点数与 patch 数量，没有收益。"""
    text = PARA * 3  # ~600 字符，低于 _SPLIT_MIN_CHARS
    assert len(_content_blocks(text)) == 1


def test_appended_segments_match_fresh_render_at_every_boundary():
    """逐批比对全部 HTML、DOM 键和思考序号，包括合并、改写、回退和淘汰。"""
    chunks = [
        PARA * 14,
        "\n\n\n",
        LIST,
        LIST,
        QUOTE,
        QUOTE,
        "~~~python\nvalue = 1\n\n",
        "print(value)\n~~~\n\n",
        "正文\n\n<think>推理",
        "</think>\n\n回答\n\n",
        "<think>继续</think>\n\n末段",
    ]
    for capacity in (3, 64):
        cache = BlockCache(max_entries=capacity)
        text = ""
        for chunk in chunks:
            text += chunk
            assert _content_blocks(text, cache) == _content_blocks(text)
        for source in (text.replace("正文", "改写"), text[:1600], text, text + "</tool>"):
            assert _content_blocks(source, cache) == _content_blocks(source)
        cache.clear()
        assert cache.prefix is None


def test_stream_prefix_reuses_only_closed_paragraphs(monkeypatch):
    from plugins.qt_frontend.widgets.render import block_render

    cache = BlockCache()
    text = PARA * 30
    _content_blocks(text, cache)
    calls = []
    original = block_render.fingerprint

    def counted(*parts):
        calls.append(parts[0])
        return original(*parts)

    monkeypatch.setattr(block_render, "fingerprint", counted)
    result = _content_blocks(text + "追加\n\n尾段", cache)
    assert calls == ["text-seg", "text-tail"]
    assert result == _content_blocks(text + "追加\n\n尾段")
    _render(text, streaming=False, cache=cache)
    assert cache.prefix is None


def test_snapshot_recovers_evicted_paragraphs_at_correct_index():
    ctx = RenderCtx(streaming=True)
    cache = BlockCache(max_entries=3)
    head = {"type": "text", "text": "开头"}
    text = PARA * 24
    first = render_message([head, {"type": "text", "text": text}], ctx, cache=cache)
    blocks = [head, {"type": "text", "text": text + "尾部"}]
    current = render_message(blocks, ctx, cache=cache, previous=first)
    assert current == render_message(blocks, ctx)
    assert len(cache) == 3
    assert all(a is b for a, b in zip(first.content, current.content[:-1], strict=True))

    # 调用方可能传入其它内容的快照，不能按下标直接套用。
    other = render_message([head, {"type": "text", "text": text.replace("中文", "英文")}], ctx)
    assert render_message(blocks, ctx, cache=cache, previous=other) == current


def test_stream_checks_fence_registration_again_on_next_batch(monkeypatch):
    from plugins.qt_frontend.widgets.render import block_render

    seen = []
    registered = set()

    def is_renderer(lang):
        seen.append(lang)
        return lang in registered

    monkeypatch.setattr(block_render, "_is_render_fence_lang", is_renderer)
    cache = BlockCache()
    text = PARA * 14 + FENCE_PY * 4
    assert len(_content_blocks(text, cache)) > 1
    assert seen == ["python"]
    registered.add("python")
    assert len(_content_blocks(text + "补充", cache)) == 1
    assert seen == ["python", "python"]
