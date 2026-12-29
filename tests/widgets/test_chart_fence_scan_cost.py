# -*- coding: utf-8 -*-
"""流式围栏检测：保持逐 chunk 语义，正文行数不放大 Python 切片次数。"""

import re

import pytest

from plugins.qt_frontend.widgets import card_render_core as core


class _TrackedText(str):
    def __new__(cls, value):
        obj = super().__new__(cls, value)
        obj.slices = 0
        return obj

    def __getitem__(self, key):
        if isinstance(key, slice):
            self.slices += 1
        return super().__getitem__(key)


def _reference(text, languages):
    """优化前的逐行状态机，独立保留为等价性参照。"""
    partial = re.search(r"(?:^|\n)[ \t]{0,3}[`~]{1,3}[a-zA-Z0-9]{0,15}$", text[-32:])
    marker = ""
    chart_pos = -1
    offset = 0
    for line in text.split("\n"):
        stripped = line.strip()
        if not marker:
            match = re.match(r"^(`{3,}|~{3,})[ \t]*([\w+.-]+)", stripped)
            if match:
                marker = match.group(1)
                if match.group(2).lower() in languages:
                    chart_pos = offset + line.find(marker)
            elif stripped.startswith(("```", "~~~")):
                marker = stripped[:3]
        elif stripped.startswith(marker):
            marker = ""
            chart_pos = -1
        offset += len(line) + 1
    # 半截开栏仍拦截，但已经配对的闭合行不能当成新开栏。
    pending = bool(partial and (partial.group().strip() not in ("```", "~~~") or marker))
    return chart_pos, chart_pos != -1 or pending


def test_prose_lines_do_not_create_per_line_slices(monkeypatch):
    """一次真实检测只处理围栏候选，不能为上千行旧正文逐行分配字符串。"""
    monkeypatch.setattr(core, "_is_render_fence_lang", lambda lang: lang == "echarts")
    text = _TrackedText(
        "普通正文与行内 `代码`，这里没有围栏。\n" * 3000
        + "普通正文含多个行内示例：" + " ```widget " * 1000
        + "\n```python\nx = 1\n```\n\n```echarts\n{}\n"
    )
    assert core._has_unclosed_chart_fence(text)
    assert text.slices <= 8, f"一次检测切片 {text.slices} 次，仍在逐行扫描旧正文"


@pytest.mark.parametrize("chunk_size", [1, 7, 40])
@pytest.mark.parametrize(
    "text",
    [
        "正文\n\n```echarts\n{\"x\": 1}\n```\n后文\n",
        "```python\nprint('```mermaid')\n~~~\n```\n~~~mermaid\ngraph TD; A-->B",
        "\t```python\nx = 1\n\t```\n\u3000~~~plugin_chart\n待渲染\n~~~\n结束",
        "正文中```echarts不是行首\n\n```\n普通代码\n```\n",
        "\n\n\r\t\n~~~html\n<div>内容</div>\n\n~~~\n尾部``",
        "```python\n\n```\n\n```widget\n{\"type\": \"html\"}",
        "~~~~plugin.chart+v2\n~~~\n内文\n~~~~\n\v\t````widget\nx\n```\n````\n",
    ],
)
def test_all_stream_prefixes_match_original_state_machine(monkeypatch, text, chunk_size):
    languages = {"echarts", "mermaid", "html", "widget", "svg", "plugin_chart", "plugin.chart+v2"}
    monkeypatch.setattr(core, "_is_render_fence_lang", lambda lang: lang.lower() in languages)
    fences = core.LiveFenceScan()
    for end in [*range(0, len(text), chunk_size), len(text)]:
        prefix = text[:end]
        pos, pending = _reference(prefix, languages)
        assert core._first_unclosed_chart_fence_pos(prefix) == pos, repr(prefix)
        assert core._has_unclosed_chart_fence(prefix) == pending, repr(prefix)
        assert fences.scan(prefix) == core._scan_chart_fences(prefix)
        assert core._has_unclosed_chart_fence(prefix, fences=fences) == pending
        assert core._tail_before_unclosed_block(prefix, fences=fences) == core._tail_before_unclosed_block(prefix)


@pytest.mark.parametrize("lookup", [core._first_unclosed_chart_fence_pos, core._has_unclosed_chart_fence])
def test_only_unclosed_fence_checks_renderer_per_scan(monkeypatch, lookup):
    languages = {"Widget-Test"}
    queried = []

    def is_render_language(lang):
        queried.append(lang)
        return lang in languages

    monkeypatch.setattr(core, "_is_render_fence_lang", is_render_language)
    prose = ("正文 ```widget 只是行内示例\n\n```python\nx = 1\n```\n\n" * 100) + "```Widget-Test\n内容"
    result = lookup(prose)
    assert result is True or result == prose.rindex("```Widget-Test")
    assert queried == ["Widget-Test"]
    languages.clear()  # 下一次扫描必须看见插件卸载，不缓存跨批结果。
    result = lookup(prose)
    assert result is False or result == -1


def test_live_fences_recheck_unclosed_plugin_and_rewrites(monkeypatch):
    languages = set()
    monkeypatch.setattr(core, "_is_render_fence_lang", languages.__contains__)
    scan = core.LiveFenceScan()
    closed = "前文\r\n~~~python\r\nx\r\n~~~\r\n"
    partial = closed + "~~~plugin\r\n秘密"
    assert scan.scan(closed) == (-1, False)
    assert scan.scan(partial) == (-1, True)
    languages.add("plugin")
    assert scan.scan(partial) == (len(closed), True)
    # 内容等长改写、回退、重新开始和协议嵌套都不能沿用已经失效的边界。
    for text in (
        partial.replace("python", "plugin").replace("~~~\r", "正文啊\r"),
        "前",
        "",
        closed + "<think>" + partial,
    ):
        assert scan.scan(text) == core._scan_chart_fences(text)
        assert core._tail_before_unclosed_block(text, fences=scan) == core._tail_before_unclosed_block(text)


def test_persistent_misaligned_chunks_skip_finished_lines(monkeypatch):
    scanned = 0
    original = core._scan_chart_fences

    def track(text):
        nonlocal scanned
        scanned += len(text)
        return original(text)

    scan = core.LiveFenceScan()
    monkeypatch.setattr(core, "_scan_chart_fences", track)
    chunk = "前文" * 50 + "\n~~~python\nx = 42\n~~~\n下一段"
    for i in range(1, 161):
        assert scan.scan(chunk * i) == (-1, False)
    assert scanned < 10 * len(chunk) * 160


@pytest.mark.parametrize("opener", ["~~~python", "`" * 3 + "plugin"])
def test_open_body_is_not_rescanned_until_another_marker(monkeypatch, opener):
    languages = set()
    monkeypatch.setattr(core, "_is_render_fence_lang", languages.__contains__)
    scan = core.LiveFenceScan()
    header = "说明\n" + opener + "\n"
    body = header + "x = 123\n" * 2000
    lengths = []
    original = core._scan_chart_fences

    def track(text):
        lengths.append(len(text))
        return original(text)

    monkeypatch.setattr(core, "_scan_chart_fences", track)
    assert scan.scan(body) == (-1, True)
    languages.add("plugin")
    for _ in range(32):
        body += "下一行\n"
        assert scan.scan(body) == original(body)
    assert sum(lengths[1:]) <= 32 * len(header)
    # 分包切在闭合符中间，或在流中改写了前缀时，以实际文本为准。
    for end in (1, 2, 3):
        part = body + opener[:end]
        assert scan.scan(part) == original(part)
    replaced = body.replace(opener, "普通段落", 1)
    assert scan.scan(replaced) == (-1, False)
