# -*- coding: utf-8 -*-
"""RichTextLabel.heightForWidth 缓存：数值等价 + 失效路径回归。

背景：QLabel 的 C++ heightForWidth 每次都全量重排 QTextDocument（同宽重复
也一样，实测 84µs/次），而布局链一次重排会对同一块查询 2~3 次。缓存后
流式 48k 场景 27 万次查询从 14.3s 压到 0.18s（基准见 docs/perf/perf-ledger.md）。

本用例守两件事：
1. 缓存值必须与 C++ 真实值逐宽度一致（任何偏差都会变成裁切/留白）。
2. 内容变化（set_html）与字号变化（FontChange）后必须失效。

运行：uv run pytest tests/perf/test_richtext_height_cache.py -v
"""
import pytest

HTMLS = [
    "<p>" + "这是一段用于校验高度缓存的中文正文，包含标点、逗号与句号。" * 3 + "</p>",
    "<ul><li>列表一：块级 reconcile 只重建尾部变化块。</li><li>列表二：增量注入经节流合并。</li></ul>",
    "<p><b>加粗</b>与<code>行内代码</code>混排，检验富文本排版路径。</p>",
    "<h3>标题</h3><p>短段落。</p>",
]


@pytest.fixture()
def labels(qapp):
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.markdown_block_viewer import RichTextLabel

    host = QWidget()
    lay = QVBoxLayout(host)
    made = []
    for i in range(8):
        lab = RichTextLabel(HTMLS[i % len(HTMLS)])
        lay.addWidget(lab)
        made.append(lab)
    host.resize(795, 2000)
    host.show()
    lay.activate()
    yield host, made
    host.deleteLater()


def _real_height(label, width):
    """绕过 Python 覆盖，直接取 QLabel C++ 实现的真实高度。"""
    from PyQt5.QtWidgets import QLabel

    return QLabel.heightForWidth(label, width)


@pytest.mark.parametrize("widths", [[795, 794, 795, 700, 320, 795]])
def test_cached_height_matches_real(labels, widths):
    _host, made = labels
    mismatches = []
    for lab in made:
        for w in widths:
            cached = lab.heightForWidth(w)
            real = _real_height(lab, w)
            if cached != real:
                mismatches.append((w, cached, real))
    assert not mismatches, f"缓存高度与真实值不一致: {mismatches[:5]}"


def test_cache_invalidated_on_content_change(labels):
    _host, made = labels
    lab = made[0]
    lab.heightForWidth(795)  # 预热缓存
    long_html = "<p>" + "内容变化的段落，长度显著增加。" * 40 + "</p>"
    lab.set_html(long_html)
    assert lab.heightForWidth(795) == _real_height(lab, 795)
    lab.set_html("<p>又变短</p>")
    assert lab.heightForWidth(795) == _real_height(lab, 795)


def test_cache_invalidated_on_font_change(labels, qapp):
    _host, made = labels
    lab = made[1]
    lab.heightForWidth(795)
    lab.setStyleSheet("QLabel { font-size:24px; color:#333; background:transparent; }")
    qapp.processEvents()
    assert lab.heightForWidth(795) == _real_height(lab, 795)
    lab.setStyleSheet("QLabel { font-size:10px; color:#333; background:transparent; }")
    qapp.processEvents()
    assert lab.heightForWidth(795) == _real_height(lab, 795)
