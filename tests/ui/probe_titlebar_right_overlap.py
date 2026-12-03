# -*- coding: utf-8 -*-
"""临时探针：主窗右上角按钮组、会话栏「更多」、工作台开关的几何关系（用完删除）。"""
from PyQt5.QtCore import QPoint, QRect


def _g(w):
    if w is None:
        return None
    r = QRect(w.mapToGlobal(QPoint(0, 0)), w.size())
    return (r.x(), r.y(), r.width(), r.height())


def test_probe_titlebar(ui_app, ui_session, qtbot):
    tm = ui_app["tm"]
    mw = ui_session
    qtbot.wait(2000)

    tb = tm.titleBar
    wc = getattr(tb, "window_controls", None)
    bar = getattr(mw, "_session_bar", None)
    area = bar._scroll_area if bar is not None else None
    holder = area.parentWidget() if area is not None else None
    top_cards = getattr(holder, "_top_card_container", None)
    owner_bar = bar._owner_title_bar() if bar is not None else None

    print("\n==== GEOMETRY ====")
    print("tm size          ", tm.width(), tm.height(), "tm global", _g(tm))
    print("mw size          ", mw.width(), mw.height(), "mw global", _g(mw))
    print("mw window()      ", type(mw.window()).__name__)
    print("tm.titleBar      ", _g(tb))
    print("wc sizeHint      ", wc.sizeHint().width(), wc.sizeHint().height())
    print("wc geometry      ", _g(wc))
    for name in ("_workbench_btn", "minBtn", "maxBtn", "closeBtn"):
        b = getattr(tb, name, None)
        print(f"  {name:16s}", _g(b), "visible:", b.isVisible() if b is not None else None)
    print("owner_title_bar  ", type(owner_bar).__name__ if owner_bar is not None else None,
          "has wc:", getattr(owner_bar, "window_controls", None) is not None)
    print("holder           ", type(holder).__name__ if holder is not None else None)
    print("top_cards        ", type(top_cards).__name__ if top_cards is not None else None,
          "visible:", top_cards.isVisible() if top_cards is not None else None,
          "height:", top_cards.height() if top_cards is not None else None)

    print("session_bar      ", type(bar).__name__, bar.isVisible() if bar is not None else None)
    if bar is not None:
        print("  surface        ", _g(bar.surface), "isWindow:", bar.surface.isWindow(), "visible:", bar.surface.isVisible())
        print("  title_row      ", _g(bar.title_row), "parent:", type(bar.title_row.parentWidget()).__name__)
        print("  bar._controls  ", _g(bar._controls))
        print("  chat_frame     ", type(bar._chat_frame).__name__ if bar._chat_frame else None,
              "geo:", _g(bar._chat_frame))
        share = getattr(mw, "_share_btn", None)
        print("  share(更多)    ", _g(share), "parent:", type(share.parentWidget()).__name__ if share is not None else None)
    print("==== END ====")
