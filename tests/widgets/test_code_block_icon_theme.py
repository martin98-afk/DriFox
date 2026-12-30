# -*- coding: utf-8 -*-
"""代码块主题解耦契约：高亮走 class，图标走 CSS mask。

背景（2026-10-30 主题切换重构）：此前 Pygments `noclasses=True` 把高亮色内联进
每个 token span 的 `style`，代码块图标按 `qrc:/icons` vs `qrc:/icons_light` 前缀
写死进 `<img src>`。两个因素叠加的后果：HTML 与主题绑定，主题一变整份 HTML 过期，
只能逐卡重跑 markdown + Pygments（单卡 40~120ms）。

改造后的契约（本文件锁死）：
1. 代码块 HTML **不含** 任何 qrc 前缀与内联高亮色，图标是 `.ci .ci-save/.ci-copy`；
2. 高亮色全部来自 `card_render_core.get_pygments_css(style)`，只生成 token 级规则
   （裸 `pre {}` / `.code-content pre {}` 会污染容器底色，必须被过滤）；
3. 深浅两套风格产出不同 CSS，且按 style 名缓存。

本文件不加载页面、不需要 WebEngine 上下文。
"""

import types

import pytest


@pytest.fixture()
def crc(monkeypatch):
    """导入 card_render_core，并在用例结束后还原图标前缀缓存。"""
    from plugins.qt_frontend.widgets import card_render_core as _crc

    monkeypatch.setattr(_crc, "_ICON_PREFIX_CACHE", _crc._ICON_PREFIX_CACHE)
    return _crc


def _render_code_block(md: str = "```python\nprint(1)\n```\n") -> str:
    from plugins.qt_frontend.widgets import card_render_core as _crc

    # 绕开 LRU（跨用例复用会带入上一轮的产物）
    return _crc._render_markdown_to_html_cached_impl.__wrapped__(md)


def test_code_block_html_is_theme_agnostic(crc):
    """代码块 HTML 不得携带主题信息（前缀/内联高亮色）。"""
    html = _render_code_block()
    assert "qrc:/icons" not in html, "图标前缀不得写进 HTML（主题切换后必须零改动）"
    assert "qrc:/icons_light" not in html
    assert "color: #" not in html.replace("color: var(", ""), "高亮色不得内联进 span"
    assert "ci-save" in html and "ci-copy" in html, "图标必须走 CSS mask 类"


def test_highlight_tokens_use_class(crc):
    """高亮 token 必须带 class（noclasses=False），否则切主题无法靠 CSS 换色。"""
    html = _render_code_block("```python\ndef f():\n    return 1\n```\n")
    assert 'class="k"' in html or 'class="nf"' in html
    assert 'style="color' not in html.split("<pre>")[1].split("</pre>")[0]


def test_pygments_css_only_token_rules(crc):
    """生成的高亮 CSS 只能有 token 规则：裸规则会覆盖代码块/diff 容器底色。"""
    css = crc.get_pygments_css("dracula")
    lines = [ln.strip() for ln in css.splitlines() if ln.strip()]
    assert lines, "高亮 CSS 不得为空"
    assert not any(ln.startswith("pre {") for ln in lines), "裸 pre 规则会污染全局 pre"
    assert not any(ln.startswith(".code-content pre {") for ln in lines), "容器底色规则必须过滤"
    assert all(ln.startswith((".code-content pre .", ".line-code .")) for ln in lines)
    # diff 与代码块两个作用域都要覆盖
    assert any(ln.startswith(".line-code .") for ln in lines)


def test_pygments_css_tracks_style(crc):
    """深/浅两套风格必须产出不同 CSS（切主题才有效果）。"""
    dark = crc.get_pygments_css("dracula")
    light = crc.get_pygments_css("friendly")
    assert dark != light
    assert dark is crc.get_pygments_css("dracula"), "同一风格必须命中缓存"


def test_render_snapshot_uses_live_prefix(crc, monkeypatch):
    """渲染快照仍携带 icon_prefix 键（线程池 API 兼容，虽已不写进 HTML）。"""
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    monkeypatch.setattr(crc, "get_tool_qrc_prefix", lambda: "qrc:/icons_light")
    stub = types.SimpleNamespace(
        _streaming=False,
        _thinking_finalized=False,
        _is_history=False,
        _tool_lazy_body=None,
    )
    snap = CodeWebViewer._collect_render_snapshot(stub, "hello", False)
    assert snap["icon_prefix"] == "qrc:/icons_light"


def test_render_snapshot_refreshes_stale_cache(crc, monkeypatch):
    """浅色冷启动：缓存还是深色默认值时，取快照这一拍必须自我纠正。"""
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    monkeypatch.setattr(crc, "_ICON_PREFIX_CACHE", "qrc:/icons")
    monkeypatch.setattr(crc, "get_tool_qrc_prefix", lambda: "qrc:/icons_light")
    stub = types.SimpleNamespace(
        _streaming=False,
        _thinking_finalized=False,
        _is_history=False,
        _tool_lazy_body=None,
    )
    snap = CodeWebViewer._collect_render_snapshot(stub, "hello", False)
    assert snap["icon_prefix"] == "qrc:/icons_light"


def test_no_value_import_of_icon_prefix():
    """静态守卫：禁止再按值导入 `_ICON_PREFIX_CACHE`（会永久陈旧）。"""
    from plugins.qt_frontend.widgets import card_viewers

    assert not hasattr(card_viewers, "_ICON_PREFIX_CACHE"), (
        "card_viewers 不得持有 _ICON_PREFIX_CACHE 的按值导入；请用 current_icon_prefix()"
    )


# ── #17 代码块高亮 memo（markdown_block_viewer._highlight_inner_cached）──
# 契约：同 key 只算一次 / style 切换必须重算 / 超限条目不进缓存仍正确。

def _hl_counter(monkeypatch):
    """给 markdown_block_viewer.highlight 套计数桩，返回调用计数列表。"""
    from plugins.qt_frontend.widgets import markdown_block_viewer as mbv

    calls = []
    real = mbv.highlight

    def counting(code, lexer, fmt):
        calls.append(1)
        return real(code, lexer, fmt)

    monkeypatch.setattr(mbv, "highlight", counting)
    return calls


def test_highlight_memo_same_key_single_compute(monkeypatch):
    """同 (code, lang, style, 字号) 二次调用命中缓存：highlight 只跑一次且输出一致。"""
    from plugins.qt_frontend.widgets import markdown_block_viewer as mbv

    calls = _hl_counter(monkeypatch)
    monkeypatch.setattr(mbv, "_is_light_theme", lambda: True)
    mbv._CODE_HIGHLIGHT_CACHE.clear()
    code = "def f():\n    return 1\n"
    first = mbv._highlight_inner_cached(code, "python")
    assert first is not None
    assert len(calls) == 1
    second = mbv._highlight_inner_cached(code, "python")
    assert second == first, "缓存命中输出必须与现算逐字节一致"
    assert len(calls) == 1, "同 key 二次调用不得重跑 highlight"


def test_highlight_memo_invalidates_on_style_switch(monkeypatch):
    """style 变化（深↔浅主题切换）key 失效：必须重算，不得脏命中旧 style 条目。"""
    from plugins.qt_frontend.widgets import markdown_block_viewer as mbv

    calls = _hl_counter(monkeypatch)
    mbv._CODE_HIGHLIGHT_CACHE.clear()
    code = "x = 1\n"
    monkeypatch.setattr(mbv, "_is_light_theme", lambda: True)
    light = mbv._highlight_inner_cached(code, "python")
    assert light is not None and len(calls) == 1
    monkeypatch.setattr(mbv, "_is_light_theme", lambda: False)
    dark = mbv._highlight_inner_cached(code, "python")
    assert dark is not None
    assert len(calls) == 2, "style 维度变化必须重算（key 分立，禁止跨 style 命中）"
    assert len(mbv._CODE_HIGHLIGHT_CACHE) == 2, "两套 style 各自持条目"


def test_highlight_memo_skips_oversized(monkeypatch):
    """高亮结果超 128K 字符不写入缓存，但本次渲染仍正确返回现算结果。

    [T3-A 迁移] 降级引入（>4000 字符返回 None，见 _QT_CODE_HIGHLIGHT_MAX_CHARS）
    后两语义数学上不可同触：降级线上方样本最高膨胀 ~15 倍（43K < 128K），
    膨胀超 128K 需 ≥32.8 倍。故本用例 monkeypatch 降级线为天文值以隔离该
    维度，专测「缓存单条上限守卫」：现算返回 + 超限不写缓存。
    降级行为本身由 test_code_widget_highlight_fallback.py::test_oversize_code_falls_back_to_none 单独覆盖。
    """
    from plugins.qt_frontend.widgets import markdown_block_viewer as mbv

    calls = _hl_counter(monkeypatch)
    monkeypatch.setattr(mbv, "_is_light_theme", lambda: True)
    monkeypatch.setattr(mbv, "_QT_CODE_HIGHLIGHT_MAX_CHARS", 10**9)
    mbv._CODE_HIGHLIGHT_CACHE.clear()
    big_code = "x = 1\n" * 4000  # 28KB 源码，class 化膨胀后必超 128K
    inner = mbv._highlight_inner_cached(big_code, "python")
    assert inner is not None, "超限条目必须照常现算返回"
    assert len(inner) > mbv._CODE_HIGHLIGHT_CACHE_MAX_ITEM_CHARS, "测试前提：输入应产生超限 HTML"
    assert all(k[0] != big_code for k in mbv._CODE_HIGHLIGHT_CACHE), "超限条目不得写入缓存"
    assert len(calls) == 1


def test_v2_code_keeps_tokens_across_themes(crc, monkeypatch):
    """深浅主题的正文应共用一次高亮，字号仍作用于外框。"""
    from plugins.qt_frontend.widgets.render.block_render import RenderCtx, _render_text_block

    calls = []
    highlight = crc.highlight

    def counted(*args):
        calls.append(1)
        return highlight(*args)

    monkeypatch.setattr(crc, "highlight", counted)
    text = "```python\ndef theme_probe():\n    return '示例'\n```\n"
    crc._highlight_block_cached.cache_clear()
    dark = RenderCtx(pygments_style="dracula", icon_prefix="qrc:/icons", code_font_size=13)
    light = RenderCtx(pygments_style="friendly", icon_prefix="qrc:/icons_light", code_font_size=13)
    larger = RenderCtx(pygments_style="friendly", code_font_size=16)
    html = _render_text_block(text, dark, True, 0)[0]
    assert '<span class="k">def</span>' in html
    assert '<span class="nf">theme_probe</span>()' in html
    assert '<span class="w">' not in html and '<span class="p">' not in html
    assert _render_text_block(text, light, True, 0)[0] == html
    assert _render_text_block(text, larger, True, 0)[0] == html.replace("font-size:13px", "font-size:16px")
    assert len(calls) == 1


@pytest.mark.parametrize(("style", "paper"), [("friendly", "#eff1f5"), ("dracula", "#282a36")])
def test_builtin_token_ink_remains_readable(crc, style, paper):
    import re

    from PyQt5.QtGui import QColor

    from plugins.qt_frontend.utils.design_tokens import _contrast_ratio

    css = crc.get_pygments_css(style)
    inks = set(re.findall(r"\scolor: (#[0-9a-fA-F]{3,6})\b", css))
    assert len(inks) >= 8
    for ink in inks:
        assert _contrast_ratio(QColor(ink), QColor(paper)) >= 4.5, (style, ink)
    sample = ".code-content pre .c1 { background-color: #cccccc; color: #777777; font-style: italic }"
    assert "background-color: #cccccc" in crc._readable_token_colors(sample, style)
    assert crc._readable_token_colors(sample, "custom") == sample
