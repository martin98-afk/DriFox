"""旧版追问只在渲染时隐藏，不生成卡片尾部推荐。"""

from plugins.qt_frontend.widgets.message_card import _inject_context_links, _render_markdown_to_html_cached_impl


def test_legacy_asks_hidden_without_affecting_body():
    src = "先说结论。\n\n顺带一提，<ask>打包体积会涨吗</ask> 这点要注意。\n\n- <ask>行尾检查能关吗</ask>\n"
    out = _inject_context_links(src)
    assert out.strip() == "先说结论。\n\n顺带一提， 这点要注意。"
    assert "<ask>" in src


def test_all_legacy_asks_hidden_without_dangling_bullets():
    src = "正文。\n" + "\n".join(f"- <ask>第{i}问</ask>" for i in range(7))
    assert _inject_context_links(src).strip() == "正文。"


def test_empty_ask_tags_removed_without_block():
    """空 / 纯空白 ask 只摘除标签，不产出区块。"""
    src = "正文。\n\n- <ask></ask>\n- <ask>   </ask>\n"
    out = _inject_context_links(src)
    assert "<ask>" not in out
    assert "ask-suggest" not in out


def test_ask_inside_code_block_untouched():
    """代码块内的 <ask> 是示例文本，不算追问。"""
    src = "示例：\n\n```\n- <ask>代码里的假追问</ask>\n```\n\n- <ask>真追问</ask>\n"
    out = _inject_context_links(src)
    assert "代码里的假追问</ask>" in out  # 原样留在代码块里
    assert 'data-type="ask"' not in out
    assert "真追问" not in out


def test_legacy_placeholders_hidden():
    src = "- <ask>原话</ask>\n- <ask>追问</ask>\n- <ask>真的会变吗</ask>\n"
    assert not _inject_context_links(src).strip()


def test_plain_text_unchanged():
    """没有追问时原文不动。"""
    src = "普通回复，没有追问。\n"
    assert _inject_context_links(src) == src


def test_no_legacy_recommendations_in_html():
    html = _render_markdown_to_html_cached_impl("正文结束。\n\n- <ask>要改配置吗</ask>\n")
    assert "正文结束。" in html
    assert "要改配置吗" not in html
    assert "ask-suggest" not in html
    assert 'data-type="ask"' not in html


# ===== 误匹配熔断：宁可残留字面量，也不能把正文当成"追问内容"摘走 =====


def test_stray_open_tag_does_not_swallow_body():
    """正文里字面写出的孤立 <ask> 不得吞掉后续正文（内容凭空消失回归）。

    流式期闭合标签还没到，正文照常显示；一旦文末 </ask> 到达，非贪婪匹配会把
    两个标签之间的整段正文当成追问摘进胶囊 —— 表现为「渲染出来又全没了」。
    """
    src = "写法：把问题放进 <ask> 标签即可。\n\n第一段正文。\n\n第二段正文。\n\n<ask>要我继续吗</ask>\n"
    out = _inject_context_links(src)
    assert "第一段正文" in out
    assert "第二段正文" in out
    assert "标签即可" in out
    assert 'data-type="ask"' not in out
    assert "要我继续吗" not in out


def test_ask_inside_think_block_untouched():
    """摘除跑在 think/tool 注入之前，块内的 <ask> 不参与收拢。"""
    src = "<think>记住用 <ask> 标签</think>\n\n正文。\n\n<ask>继续吗</ask>\n"
    out = _inject_context_links(src)
    assert "<think>记住用 <ask> 标签</think>" in out
    assert "正文。" in out
    assert 'data-type="ask"' not in out


def test_ask_inside_tool_block_untouched():
    """工具块内同理：块内 ask 留在块里，不搬到文末。"""
    src = "<tool>\nname: x\nresult: 用 <ask> 标签\n</tool>\n\n正文。\n\n<ask>继续吗</ask>\n"
    out = _inject_context_links(src)
    assert "result: 用 <ask> 标签" in out
    assert "正文。" in out
    assert 'data-type="ask"' not in out


def test_ask_inside_inline_code_untouched():
    """行内代码里的 <ask> 是示例，原样保留。"""
    src = "用法：`<ask>问题</ask>` 这样写。\n\n<ask>继续吗</ask>\n"
    out = _inject_context_links(src)
    assert "`<ask>问题</ask>`" in out
    assert 'data-type="ask"' not in out


def test_malformed_close_tag_not_an_ask():
    """闭合标签写错（</ ask>）时整段不是追问，原文不动。"""
    src = "说明：<ask>你的问题</ ask>\n\n正文。\n\n<ask>继续吗</ask>\n"
    out = _inject_context_links(src)
    assert "<ask>你的问题</ ask>" in out
    assert "正文。" in out
    assert 'data-type="ask"' not in out


# ===== 非正文区间保护：这些块里的 <ask> 是示例/卡片正文，摘走 = 丢字 =====


def test_ask_inside_indented_code_block_untouched():
    """缩进代码块（4 空格）里的 <ask> 是示例，必须原样保留。

    回归背景：_CODE_BLOCK_PATTERN 只认 ``` 围栏，缩进代码块不在保护区间内 →
    文档示例里的 <ask>问题</ask> 会被摘走且走「删除不展示」分支，纯丢字。
    """
    src = "示例：\n\n    <ask>问题</ask>\n\n正文。\n\n<ask>继续吗</ask>\n"
    out = _inject_context_links(src)
    assert "<ask>问题</ask>" in out
    assert "正文。" in out
    assert 'data-type="ask"' not in out
    assert "继续吗" not in out


def test_ask_inside_indented_code_block_non_placeholder_untouched():
    """缩进代码块里的非占位词 <ask> 也不得被搬进文末胶囊。"""
    src = "配置示例：\n\n    <ask>要改成什么格式</ask>\n"
    out = _inject_context_links(src)
    assert "<ask>要改成什么格式</ask>" in out
    assert "ask-suggest" not in out


def test_ask_inside_plan_block_untouched():
    """plan 块由 _inject_tag_cards 渲染成卡片，块内 <ask> 属卡片正文 → 不摘。"""
    src = "<plan>\n目标：x\n追问：<ask>想接着做哪块？</ask>\n</plan>\n\n正文。\n"
    out = _inject_context_links(src)
    assert "<ask>想接着做哪块？</ask>" in out
    assert "ask-suggest" not in out


def test_ask_inside_mood_block_untouched():
    """mood 等人格块同理。"""
    src = "<mood>\n<ask>要接着聊吗？</ask>\n</mood>\n\n正文。\n"
    out = _inject_context_links(src)
    assert "<ask>要接着聊吗？</ask>" in out
    assert "ask-suggest" not in out


def test_ask_inside_system_reminder_untouched():
    """hook 提示词模板示例常出现在 system-reminder 里 → 不得变成用户可见胶囊。"""
    src = "<system-reminder>\n格式：\n- <ask>追问内容</ask>\n</system-reminder>\n\n正文。\n\n<ask>继续吗</ask>\n"
    out = _inject_context_links(src)
    assert "<ask>追问内容</ask>" in out
    assert 'data-type="ask"' not in out
    assert "继续吗" not in out


def test_ask_inside_hook_block_untouched():
    """<hook event="X"> 块（旧格式 hook 注入）同理。"""
    src = '<hook event="Stop">\n- <ask>原话</ask>\n</hook>\n\n正文。\n\n<ask>继续吗</ask>\n'
    out = _inject_context_links(src)
    assert "<ask>原话</ask>" in out
    assert 'data-type="ask"' not in out


def test_ask_inside_unclosed_fence_untouched():
    """未闭合代码块（流式中间态）里的 <ask> 不得被摘走。"""
    src = "示例：\n```html\n<div><ask>问题</ask></div>\n"
    out = _inject_context_links(src)
    assert "<ask>问题</ask>" in out
    assert "ask-suggest" not in out


def test_real_followups_hidden_among_examples():
    """混合场景：代码示例原样保留，旧推荐不再渲染。"""
    src = (
        "格式说明：\n\n"
        "    <ask>示例内容</ask>\n\n"
        "```\n<ask>代码里的示例</ask>\n```\n\n"
        "行内示例 `<ask>行内</ask>` 就这些。\n\n"
        "正文结束。\n\n"
        "- <ask>真追问一</ask>\n"
        "- <ask>真追问二</ask>\n"
    )
    out = _inject_context_links(src)
    assert 'data-type="ask"' not in out
    assert "示例内容" in out
    assert "代码里的示例" in out
    assert "行内" in out
    assert "真追问一" not in out and "真追问二" not in out


def test_inline_tag_name_does_not_swallow_followups():
    """正文里写出来的标签名（行内代码里的 `` `<tool>` ``）不得当成未闭合协议块。

    回归：表格里出现 `` `<tool>` `` 时，协议块正则把它当成 `<tool>` 开标签、
    一路吞到文末，真正的追问落在「保护区」里被跳过 —— 表现为卡片底部原样
    冒出 `- <ask>…</ask>` 字面量，没有被正确隐藏。
    """
    src = (
        "| 项 | 判定 |\n|---|---|\n"
        "| I-1 | content 截断到下一个 `<tool>` 开标签 |\n\n"
        "正文结束。\n\n"
        "- <ask>这轮改动可以提交了吗？</ask>\n"
    )
    out = _inject_context_links(src)
    assert "<ask>" not in out, out
    assert 'data-type="ask"' not in out
    assert "这轮改动可以提交了吗？" not in out


def test_plain_stream_skips_protocol_scans(monkeypatch):
    from plugins.qt_frontend.widgets import card_render_core as render

    def unexpected_scan():
        raise AssertionError("没有完整追问时不扫描代码示例和插件协议区间")

    monkeypatch.setattr(render, "_ask_proto_block_pattern", unexpected_scan)
    for text in ("普通段落。", "未闭合 <ask>追问", "参考 [链接](https://example.org)"):
        assert render._inject_context_links(text) == text
    assert 'data-action="jump"' in render._inject_context_links("[继续](jump)")
