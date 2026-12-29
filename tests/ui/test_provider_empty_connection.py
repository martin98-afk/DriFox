"""只有连接、没有启用模型时，保留输入并引导到原供应商。"""

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QPushButton

pytestmark = pytest.mark.ui


@pytest.mark.parametrize(
    ("models", "current"),
    [([], ""), (["local-chat"], ""), (["local-chat"], "local-chat")],
    ids=["empty", "disabled", "history-disabled"],
)
def test_empty_provider_keeps_draft_and_opens_exact_config(
    ui_app, qtbot, monkeypatch, tmp_path, ui_capture, models, current
):
    from plugins.qt_frontend.widgets.cards.settings.provider_edit_web_card import _CUSTOM_PROVIDER

    window, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session()
    cfg = {
        "config_id": "local-b",
        "name": "本地服务",
        "provider_name": _CUSTOM_PROVIDER,
        "API_URL": "http://127.0.0.1:1/v1",
        "模型名称": current,
        "模型列表": models,
        "模型关闭列表": list(models),
        "认证方式": "none",
    }
    other = {**cfg, "config_id": "local-a"}
    monkeypatch.setattr(window, "_valid_configs", {"local-a": other, "local-b": cfg})
    monkeypatch.setattr(window, "_get_session_model_config", lambda *_: cfg)
    path = tmp_path / "报告.md"
    path.touch()
    editor = window.input_area
    editor.setPlainText("请总结这份文件")
    window._on_files_dropped([str(path)])
    text = editor.toPlainText()
    try:
        qtbot.keyClick(editor, Qt.Key_Return)
        warning = window._missing_model_warning
        assert warning.isVisible() and not editor.send_btn.is_stop_mode()
        assert editor.toPlainText() == text and window._attachments == [str(path)]
        qtbot.mouseClick(editor.send_btn, Qt.LeftButton)
        assert window._missing_model_warning is warning
        ui_capture(tm, "blocked-no-model")
        # 同一份配置已补齐时，仍挂在窗口上的旧提示不能把用户带回设置。
        with monkeypatch.context() as patched:
            patched.setattr(window, "_get_session_model_config", lambda *_: {**cfg, "模型名称": "new-model"})
            window._open_model_selector_for_draft(window._input_draft_key(), "local-b")
            assert not tm._settings_fullwindow_active
        button = next(b for b in warning.findChildren(QPushButton) if b.text() == "去启用模型")
        qtbot.mouseClick(button, Qt.LeftButton)
        qtbot.waitUntil(lambda: tm._settings_fullwindow_active)
        card = tm._settings_fullwindow_card
        page = card.providerWebSection
        qtbot.waitUntil(lambda: page._committed_height > 0 and not page._waiting_for_content, timeout=10000)
        form = card._active_provider_form
        assert form.provider_info["config_id"] == "local-b"

        def label():
            values = []
            page._view.runJavaScript("document.querySelector('.pr-form-save')?.textContent", values.append)
            qtbot.waitUntil(lambda: bool(values))
            return values[0]

        qtbot.waitUntil(lambda: label() == "仅保存配置")
        ui_capture(tm, "setup-disabled" if models else "setup-empty")
        if models:
            form._dispatch('pe:model:batch:enable:["local-chat"]')
        else:
            form._dispatch("pe:model:add:local-chat")
        qtbot.waitUntil(lambda: label() == "保存")
        form._set_fetch_running(True)
        with qtbot.assertNotEmitted(form.saved):
            form._on_save()
        assert card._active_provider_form is form
        form._set_fetch_running(False)
        card._nav_back_btn.click()
        qtbot.waitUntil(tm._settings_fullwindow_host.isHidden)
        assert editor.toPlainText() == text and window._attachments == [str(path)]
    finally:
        if tm._settings_fullwindow_active:
            tm._settings_fullwindow_card._nav_back_btn.click()
            qtbot.waitUntil(tm._settings_fullwindow_host.isHidden)
        window._clear_input_area()
        window._clear_attachments()


def test_manual_model_saves_without_extra_add_click(ui_app, qtbot, monkeypatch, ui_capture):
    from plugins.qt_frontend.widgets.cards.global_card_controller import get_global_card_controller
    from plugins.qt_frontend.widgets.cards.settings.provider_edit_web_card import _CUSTOM_PROVIDER

    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    saved = []
    controller = get_global_card_controller()
    monkeypatch.setattr(controller, "_on_inline_provider_edit_saved", lambda name, info, new: saved.append(info))
    controller.open_provider_workspace(
        "edit", "demo", {"provider_name": _CUSTOM_PROVIDER, "API_URL": "http://127.0.0.1:1/v1", "模型列表": []}
    )
    card = tm._settings_fullwindow_card
    page = card.providerWebSection
    view = page._view

    def read(js):
        result = []
        view.runJavaScript(js, result.append)
        qtbot.waitUntil(lambda: bool(result))
        return result[0]

    def click(selector):
        x, y = read(
            f"""(() => {{
                const r = document.querySelector('{selector}').getBoundingClientRect();
                return [r.x + r.width / 2, r.y + r.height / 2];
            }})()"""
        )
        qtbot.mouseClick(view, Qt.LeftButton, pos=QPoint(round(x), round(y)))

    try:
        qtbot.waitUntil(lambda: page._committed_height > 0 and not page._waiting_for_content, timeout=10000)
        label = "document.querySelector('.pr-form-save')?.textContent"
        qtbot.waitUntil(lambda: read(label) == "仅保存配置")
        click(".models-toolbar input")
        qtbot.keyClicks(view, "partial")
        qtbot.waitUntil(
            lambda: read("document.querySelector('.models .plugins-empty').textContent.includes('partial')")
        )
        click(".model-add-suggestion")
        qtbot.waitUntil(lambda: read("document.activeElement.classList.contains('models-add-input')"))
        assert read(label) == "仅保存配置"
        qtbot.keyClicks(view, "local-fast")
        qtbot.waitUntil(lambda: read(label) == "添加并保存")
        qtbot.keyClick(view, Qt.Key_Escape)
        qtbot.waitUntil(lambda: read(label) == "仅保存配置")
        assert not card._active_provider_form._models
        click(".model-add-suggestion")
        qtbot.waitUntil(lambda: read(label) == "添加并保存")
        ui_capture(tm, "model-save-direct")
        click(".pr-form-save")
        qtbot.waitUntil(lambda: bool(saved))
        assert saved[0]["模型列表"] == ["local-fast"]
        assert saved[0]["模型名称"] == "local-fast"
    finally:
        card._nav_back_btn.click()
        qtbot.waitUntil(tm._settings_fullwindow_host.isHidden)
