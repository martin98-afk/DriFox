"""测量原 Qt 在空配置启动、实际键入和 Servo 历史点击后的可见消息。"""

import json
import statistics
import time


def measure(app):
    from PyQt5.QtCore import QEvent, Qt
    from PyQt5.QtGui import QKeyEvent

    result = {}
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    tm = TabManagerWindow.get_instance()
    assert tm is not None
    chat = tm.get_current_window()
    assert chat is not None
    box = chat.input_area
    keys = []
    for i in range(24):
        start = time.perf_counter_ns()
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            app.sendEvent(box, QKeyEvent(kind, Qt.Key.Key_Z, Qt.KeyboardModifier.NoModifier, "z"))
        yield 0
        assert box.toPlainText() == "z" * (i + 2)
        assert not box.grab().isNull()
        keys.append((time.perf_counter_ns() - start) / 1e6)
        yield 10
    box.clear()
    panel = tm._tab_panel
    tm._update_shared_launcher()
    while True:
        page = getattr(panel, "_history_page", None)
        if page is not None and page._ready and page.isVisible() and page._frame_received:
            break
        yield 10
    history = chat.history_manager
    sessions = {"speed-a": "项目一的记录", "speed-b": "项目二的记录"}
    for sid, title in sessions.items():
        history.save_session(
            title=title,
            session_id=sid,
            project=chat._current_project or "默认项目",
            messages=[{"role": "user", "content": title}, {"role": "assistant", "content": f"已收到 {title}"}],
        )
        history.flush()
        assert history.get_session_by_session_id(sid)
    chat._notify_history_data_changed()
    page.refresh()
    yield 450

    def visible_answer(title):
        for i in range(chat.chat_layout.count()):
            card = chat.chat_layout.itemAt(i).widget()
            if getattr(card, "role", None) != "assistant" or not card.isVisible() or not card._lazy_rendered:
                continue
            if (
                title in str(card._content_data)
                and card.viewer
                and getattr(card.viewer, "_is_js_ready", True)
                and getattr(card.viewer, "_frame_received", True)
                and not card.visibleRegion().isEmpty()
            ):
                return True
        return False

    switches = []
    cleared = []
    for sid, title in list(sessions.items()) * 5:
        js = """(() => {
            const b = [...document.querySelectorAll('.pick')].find(x => (x.getAttribute('aria-label') || x.title.split(' · ')[0]) === %s);
            if (!b) return false;
            b.click();
            return true;
        })()""" % json.dumps(title)
        fired = []
        start = time.perf_counter_ns()
        page._view.page().runJavaScript(js, fired.append)
        while not fired:
            yield 3
        assert fired[0], title
        while chat.backend.selected_session_id != sid or not visible_answer(title):
            if time.perf_counter_ns() - start > 5e9:
                raise TimeoutError(f"历史回复未显示 {title}")
            yield 3
        assert not chat.chat_scroll_area.viewport().grab().isNull()
        switches.append((time.perf_counter_ns() - start) / 1e6)
        # 首帧已经就绪时旧卡片有可能还在淡出。另记完全撤罩时间，避免把后台就绪当作最终画面。
        gate = chat.__dict__.get("_history_first_paint_controller")
        while gate and (gate.is_waiting or gate._fading is not None):
            yield 3
        assert chat.backend.selected_session_id == sid and visible_answer(title)
        assert not chat.chat_scroll_area.viewport().grab().isNull()
        cleared.append((time.perf_counter_ns() - start) / 1e6)
        yield 100
    result.update(
        key_ms=statistics.median(keys),
        switch_ms=statistics.median(switches),
        clear_ms=statistics.median(cleared),
        keys=keys,
        switches=switches,
        cleared=cleared,
    )
    from plugins.qt_frontend.widgets.cards.settings.plugin_settings_page import PluginSettingsPage

    settings = PluginSettingsPage()
    settings.resize(980, 600)
    settings._status_combo.setCurrentIndex(settings._status_combo.findData("all"))
    settings.reload()
    settings.show()
    while settings._row_timer.isActive():
        yield 10
    yield 100
    assert len(settings._rows) == len(settings._entries) > 10
    times, names = [], {}
    for query in ("s", "sy", "sys", "syst", "syste", "system", "system-", "system-c", "system-co", "system-con"):
        start = time.perf_counter_ns()
        settings._search.setText(query)
        while settings._search_timer.isActive() or settings._keyword != query:
            yield 2
        visible = sorted(r._entry.info.name for r in settings._rows if r.isVisible())
        assert "system-context" in visible and set(visible) == settings._visible_names, (query, visible)
        assert not settings.grab().isNull()
        times.append((time.perf_counter_ns() - start) / 1e6)
        names[query] = visible
        yield 25
    settings.close()
    settings.deleteLater()
    result.update(search_ms=statistics.median(times), searches=times, search_results=names)
    return result
