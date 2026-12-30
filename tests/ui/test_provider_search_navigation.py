"""从供应商列表搜索到编辑、查看停用模型和添加模板的整窗操作。"""

import pytest
from PyQt5.QtCore import QPoint, Qt


@pytest.mark.ui
def test_provider_search_navigation(ui_app, qtbot, monkeypatch, ui_capture):
    from plugins.qt_frontend.widgets.cards.global_card_controller import get_global_card_controller
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import _ProviderListBridge

    providers = {
        "demo:1": {
            "provider_name": "Demo",
            "模型名称": "alpha",
            "模型列表": ["alpha", "gamma-pro", "gamma-mini"],
            "模型关闭列表": ["gamma-pro"],
        },
        "other": {"provider_name": "Other", "模型名称": "alpha"},
    }
    selected = []
    monkeypatch.setattr(_ProviderListBridge, "_providers", lambda self: providers)
    monkeypatch.setattr(_ProviderListBridge, "_select_provider", lambda self, key: selected.append(key))
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    controller = get_global_card_controller()
    controller.open_provider_workspace()
    card = tm._settings_fullwindow_card
    page = card.providerWebSection
    original = tm.size()
    tm.resize(900, 600)

    def read(js):
        result = []
        page._view.runJavaScript(js, result.append)
        qtbot.waitUntil(lambda: bool(result))
        return result[0]

    def click(selector):
        x, y = read(
            f"""(() => {{
                const r = document.querySelector('{selector}').getBoundingClientRect();
                return [r.x + r.width / 2, r.y + r.height / 2];
            }})()"""
        )
        qtbot.mouseClick(page._view, Qt.LeftButton, pos=QPoint(round(x), round(y)))

    try:
        qtbot.waitUntil(lambda: page._committed_height > 0 and not page._waiting_for_content, timeout=10000)
        card.llmProviderCard._refresh_items()
        rows = "document.querySelectorAll('.provider-row').length"
        qtbot.waitUntil(lambda: read(rows) == 2)
        view = page._view
        click(".pr-search input")
        qtbot.keyClicks(view, "alpha")
        qtbot.keyClick(view, Qt.Key_Return)
        qtbot.waitUntil(lambda: read("document.activeElement.classList.contains('provider-row')"))
        assert not selected and not card.is_provider_inline_active()
        click(".pr-search input")
        qtbot.keyClick(view, Qt.Key_Escape)
        qtbot.keyClicks(view, "demo pro")
        qtbot.keyClick(view, Qt.Key_Return)
        query = "document.querySelector('.models-toolbar input')?.value"
        qtbot.waitUntil(lambda: read(query) == "gamma-pro")
        qtbot.waitUntil(lambda: read("document.querySelectorAll('.model-row').length") == 1)
        assert not selected
        assert read("document.querySelector('.model-row').dataset.enabled") == "false"
        assert read("document.querySelector('.pr-guide').hidden")

        def save_visible():
            viewport = page._outer_area().viewport()
            offset = view.mapTo(viewport, QPoint()).y()
            top = read("document.querySelector('.pr-form-save').getBoundingClientRect().top")
            return 0 <= top + offset <= viewport.height() - 30

        qtbot.waitUntil(save_visible)
        ui_capture(tm, "model-direct")
        click(".models-toggle")
        qtbot.waitUntil(
            lambda: read("document.querySelector('.models .plugins-empty button')?.textContent") == "显示停用的模型"
        )
        click(".models .plugins-empty button")
        qtbot.waitUntil(lambda: read("document.querySelectorAll('.model-row').length") == 1)
        assert read(query) == "gamma-pro"
        qtbot.keyClick(view, Qt.Key_Escape)

        def suggest(name):
            qtbot.keyClicks(view, name)
            # 空提示节点会被复用，等本次搜索的可见结果，避免点中上一轮的隐藏按钮。
            empty = "document.querySelector('.models .plugins-empty:not([hidden])')"
            qtbot.waitUntil(lambda: name in (read(f"{empty}?.textContent") or ""))
            assert read(f"{empty}.querySelector('button').textContent") == "手动添加模型"
            click(".model-add-suggestion")
            qtbot.waitUntil(lambda: read("document.querySelector('.models-add-input:focus')?.value") == name)

        suggest("unused-query")
        qtbot.keyClick(view, Qt.Key_Escape)
        qtbot.waitUntil(lambda: read("document.querySelector('.models-add-row').hidden"))
        qtbot.keyClick(view, Qt.Key_Escape)
        qtbot.waitUntil(lambda: read(query) == "")
        suggest("missing-model")
        assert "missing-model" not in card._active_provider_form._models
        assert read("document.querySelector('.model-add-suggestion').offsetHeight") == 0
        ui_capture(tm, "model-manual")
        qtbot.keyClick(view, Qt.Key_Return)
        qtbot.waitUntil(lambda: "missing-model" in card._active_provider_form._models)
        qtbot.waitUntil(lambda: read("document.querySelector('.model-row')?.dataset.model") == "missing-model")
        qtbot.keyClick(view, Qt.Key_Escape)
        qtbot.waitUntil(lambda: read("document.querySelector('.models-add-row').hidden"))
        saved = []
        monkeypatch.setattr(card._active_provider_form, "_on_save", lambda: saved.append(True))
        qtbot.keyClick(view, Qt.Key_S, modifier=Qt.ControlModifier)
        qtbot.waitUntil(lambda: saved == [True])
        controller._provider_inline_back()
        search = "document.querySelector('.pr-search input').value"
        qtbot.waitUntil(lambda: read(search) == "demo pro")
        ui_capture(tm, "provider-match")
        click(".provider-row")
        qtbot.waitUntil(lambda: card.is_provider_inline_active())
        assert not selected
        controller._provider_inline_back()
        qtbot.waitUntil(lambda: read("!document.querySelector('.pr-view-list').hidden"))
        click(".provider-use")
        qtbot.waitUntil(lambda: selected == ["demo:1"])
        selected.clear()
        click(".pr-search input")
        qtbot.keyClick(view, Qt.Key_Escape)
        qtbot.keyClicks(view, "OpenAI")
        qtbot.waitUntil(lambda: read(rows) == 0)
        ui_capture(tm, "provider-no-match")
        click(".pr-view-list .pr-empty button")
        qtbot.waitUntil(lambda: read("!document.querySelector('.pr-view-wall').hidden"))
        assert read(search) == "OpenAI"
        assert "设为默认" not in read("document.querySelector('.pr-guide').textContent")
        ui_capture(tm, "provider-find-template")
        click(".pr-return")
        qtbot.waitUntil(lambda: read("!document.querySelector('.pr-view-list').hidden"))
        assert read(search) == "OpenAI"
        click(".pr-search .plugins-clear")
        qtbot.waitUntil(lambda: read(rows) == 2)
        click(".provider-row")
        qtbot.waitUntil(lambda: selected == ["demo:1"])
    finally:
        card._nav_back_btn.click()
        qtbot.waitUntil(tm._settings_fullwindow_host.isHidden)
        tm.resize(original)


@pytest.mark.ui
def test_history_disabled_model_offers_other_enabled_choices(ui_app, qtbot, monkeypatch, ui_capture):
    """历史模型已关闭，但原供应商仍有其他模型，用户应能直接选模。"""
    from PyQt5.QtWidgets import QPushButton

    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session()
    cfg = {
        "provider_name": "Demo",
        "API_URL": "http://127.0.0.1:1/v1",
        "模型名称": "active-chat",
        "模型列表": ["old-chat", "active-chat"],
        "模型关闭列表": ["old-chat"],
    }
    monkeypatch.setattr(window, "_valid_configs", {"local-demo": cfg})
    monkeypatch.setattr(window, "_current_provider_name", "local-demo")
    monkeypatch.setattr(window, "_current_model_name", "active-chat")
    session = window.backend.session_by_id(window._current_session_id)
    monkeypatch.setitem(session.metadata, "model", {"config_id": "local-demo", "model_name": "old-chat"})
    assert window._get_session_model_config(window._current_session_id)["模型名称"] == "old-chat"
    editor = window.input_area
    editor.setPlainText("请保留这条草稿")
    try:
        qtbot.keyClick(editor, Qt.Key_Return)
        warning = window._missing_model_warning
        assert warning.isVisible() and not editor.send_btn.is_stop_mode()
        assert editor.toPlainText() == "请保留这条草稿"
        assert not warning.property("setupId")
        assert "原模型已停用" in warning.contentLabel.text()
        assert any(button.text() == "选择模型" for button in warning.findChildren(QPushButton))
        ui_capture(ui_app["tm"], "history-model-disabled")
        warning.close()
    finally:
        window._clear_input_area()
