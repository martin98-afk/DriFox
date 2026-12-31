"""获取 CodeWebViewer 真正使用的骨架模板和渲染后的页面。"""

from functools import cache
from inspect import getsource


@cache
def skeleton_source() -> str:
    """源码检查保留模板里的双花括号、占位符和注入位置。"""
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    return getsource(CodeWebViewer._load_skeleton)


def rendered_skeleton(qtbot, monkeypatch) -> str:
    """执行生产模板，截获交给视图的页面，无需加载浏览器。"""
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    documents = []
    monkeypatch.setattr(CodeWebViewer, "_show_skeleton", lambda self, document: documents.append(document))
    qtbot.addWidget(CodeWebViewer())
    assert len(documents) == 1
    return documents[0].inline_html
