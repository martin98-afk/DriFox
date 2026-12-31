"""服务商表单后台任务不应跨连接落地或持有已关闭的编辑器。"""

import gc
import weakref
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtTest import QSignalSpy

from plugins.model_backend.registries.provider_registry import ProviderDef, ProviderRegistry
from plugins.qt_frontend.qt.info_bar import InfoBar
from plugins.qt_frontend.widgets.cards.settings.provider_edit_card import ProviderEditCard
from plugins.qt_frontend.widgets.cards.settings.provider_edit_web_card import ProviderEditWebCard


@pytest.fixture
def local_provider(qapp, monkeypatch):
    for category in ("info", "warning", "error", "success"):
        monkeypatch.setattr(InfoBar, category, lambda *args, **kwargs: None)
    registry = ProviderRegistry()
    provider = ProviderDef(name="示例", api_url="https://local.invalid/v1", auth_type="none")
    registry.register(provider, source="plugin:test")
    monkeypatch.setattr(ProviderRegistry, "get_instance", lambda: registry)
    return provider


def _native(qtbot):
    card = ProviderEditCard("示例", {"模型列表": ["original"]}, is_new=False)
    qtbot.addWidget(card)
    return card


def _worker(fn, *args):
    worker = Thread(target=fn, args=args)
    worker.start()
    worker.join(3)
    assert not worker.is_alive()


def test_native_queued_login_cannot_fill_after_abort(local_provider, qtbot, qapp):
    card = _native(qtbot)
    card._login_running = True
    changes = QSignalSpy(card.loginSuccess)
    _worker(card._do_login_thread, lambda: {"api_key": "old"}, card._login_generation)
    card._abort_login()
    card._login_running = True
    qapp.processEvents()
    assert not changes and card._login_running
    assert card.apiKeyEdit.text() == ""


@pytest.mark.parametrize("field", ["apiUrlCombo", "apiKeyEdit", "capabilityCombo"])
def test_native_queued_fetch_stays_with_connection(local_provider, qtbot, qapp, field):
    card = _native(qtbot)
    changes = QSignalSpy(card.fetchSuccess)
    _worker(card._do_fetch_thread, lambda: (["stale"], ["hidden"]))
    control = getattr(card, field)
    if field == "apiKeyEdit":
        control.setText("updated")
    else:
        control.setCurrentText("updated")
    qapp.processEvents()
    assert not changes and card.fetchBtn.isEnabled()
    assert card.modelListEditor.get_models() == ["original"]
    assert not card._fetched_models and not card._filtered_out_models


@pytest.mark.parametrize("output", [None, "bad response", {"error": "failed"}, ("error", [])])
def test_bad_hook_output_releases_button_without_installing_bad_models(local_provider, qtbot, output):
    card = _native(qtbot)
    local_provider.capabilities["models_hook"] = lambda _: output
    failures = QSignalSpy(card.fetchFailed)
    card._on_fetch_models()
    qtbot.waitUntil(card.fetchBtn.isEnabled, timeout=1500)
    assert len(failures) == 1
    assert card.modelListEditor.get_models() == ["original"]


def test_native_local_provider_uses_declared_auth_without_key(local_provider, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_card

    card = _native(qtbot)
    calls = []

    def fetch(*args):
        calls.append(args)
        return ["one"]

    monkeypatch.setattr(provider_edit_card, "fetch_provider_models", fetch)
    with qtbot.waitSignal(card.fetchSuccess, timeout=1500):
        card._on_fetch_models()
        card._on_fetch_models()
    assert len(calls) == 1 and calls[0][3] == "none"
    assert card.modelListEditor.get_models() == ["one", "original"]


@pytest.mark.parametrize("editor", [ProviderEditCard, ProviderEditWebCard])
def test_pending_fetch_does_not_keep_closed_form_or_page(local_provider, editor):
    entered, finish, returned = Event(), Event(), Event()

    def fetch(_):
        entered.set()
        try:
            finish.wait(5)
            return ["late"]
        finally:
            returned.set()

    local_provider.capabilities["models_hook"] = fetch
    kwargs = {"embedded_page": SimpleNamespace(call_js=lambda *_: None)} if editor is ProviderEditWebCard else {}
    card = editor("saved-id", {"provider_name": "示例", "模型列表": ["one"]}, is_new=False, **kwargs)
    ref = weakref.ref(card)
    card._on_fetch_models()
    try:
        assert entered.wait(2)
        card.dispose()
        del card
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        gc.collect()
        assert ref() is None
    finally:
        finish.set()
        assert returned.wait(2)


def test_embedded_model_payload_is_released_and_rebuilt_from_live_values(local_provider, qtbot):
    class Payload(list):
        pass

    seen = []

    def capture(method, *args):
        if method == "__setProviderForm":
            rows = args[0]["sections"][-1]["rows"]
            items = next(row["items"] for row in rows if row["type"] == "models")
            seen.append((weakref.ref(items), [item["enabled"] for item in items]))

    card = ProviderEditWebCard(
        "示例", {"模型列表": ["one", "two"]}, is_new=False, embedded_page=SimpleNamespace(call_js=capture)
    )
    qtbot.addWidget(card)
    build = card._model_items
    card._model_items = lambda: Payload(build())
    card.activate_embedded()
    assert seen[-1][1] == [True, True]
    assert seen[-1][0]() is None
    card._write_value("pe:model_on:one", "false")
    card.activate_embedded()
    assert seen[-1][1] == [False, True]


def test_catalog_cache_drops_removed_models_and_resolves_again(local_provider, qtbot, monkeypatch):
    from plugins.model_backend.core.modelmeta import model_capabilities

    prices = {"one": 1.0, "two": 2.0}
    monkeypatch.setattr(
        model_capabilities, "resolve_capabilities_for_model", lambda model, provider: {"cost": {"input": prices[model]}}
    )
    card = ProviderEditWebCard(
        "示例", {"模型列表": ["one", "two"]}, is_new=False, embedded_page=SimpleNamespace(call_js=lambda *_: None)
    )
    qtbot.addWidget(card)
    assert card._model_items()[0]["prices"]["input"] == "$1.00"
    card._remove_model("one")
    assert set(card._caps_cache) == {"two"}
    prices["one"] = 2.5
    card._restore_model("one")
    assert card._model_items()[0]["prices"]["input"] == "$2.50"
    prices["one"] = 0.0
    card.refresh_after_catalog_update()
    assert card._model_items()[0]["prices"]["input"] == "$0.00"


def test_custom_capability_survives_plugin_unload_in_both_lists(local_provider, qtbot, monkeypatch):
    from PyQt5.QtGui import QIcon

    from plugins.qt_frontend.qt import ConfigItem
    from plugins.qt_frontend.widgets.cards.settings import provider_setting_card as native
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    providers = {
        "one": {"provider_name": "示例"},
        "two": {"provider_name": "other", "capability_type": "local_speech"},
        "three": {"provider_name": "other", "capability_type": "image_generation"},
    }
    settings = LLMSettingsCard.__new__(LLMSettingsCard)
    settings.llmProviderCard = SimpleNamespace(_providers=lambda: providers, _default_provider=lambda: "two")
    row = settings._provider_schema(include_wall=False)["sections"][0]["rows"][0]
    assert [group["key"] for group in row["groups"]] == ["API", "local_speech", "image_generation"]
    assert row["groups"][1]["items"][0]["default"]
    assert row["groups"][2]["items"][0]["name"] == "other #2"

    cfg = ConfigItem("Test", "SavedProviders", {})
    default = ConfigItem("Test", "SelectedModel", "")
    read = native.qconfig.get
    monkeypatch.setattr(native.qconfig, "get", lambda item: providers if item is cfg else read(item))
    card = native.ProviderListSettingCard(QIcon(), cfg, default, "服务商")
    qtbot.addWidget(card)
    assert [label.text() for label in card._group_headers] == ["API（1）", "local_speech（1）", "图像生成（1）"]


def test_released_selector_document_cannot_redirect_new_picker(qtbot):
    from PyQt5.QtCore import QObject

    from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent, _PickerBridge

    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    channel = QObject(picker)
    old = _PickerBridge(picker, channel)
    picker._bridge = _PickerBridge(picker, channel)
    for name, signal in (
        ("params", picker.paramsRequested),
        ("create", picker.addRequested),
        ("dismiss", picker.closeRequested),
    ):
        events = QSignalSpy(signal)
        getattr(old, name)()
        assert not events
        getattr(picker._bridge, name)()
        assert len(events) == 1


def test_provider_search_reuses_rows_and_focus_tracks_default(local_provider, qtbot, monkeypatch):
    from PyQt5.QtGui import QIcon

    from plugins.qt_frontend.qt import ConfigItem
    from plugins.qt_frontend.widgets.cards.settings import provider_setting_card as native

    providers = {
        "one": {"provider_name": "示例", "模型名称": "current", "模型列表": ["current", "hidden"]},
        "two": {"provider_name": "示例", "模型名称": "other"},
    }
    cfg = ConfigItem("Test", "SavedProviders", {})
    default = ConfigItem("Test", "SelectedModel", "")
    read = native.qconfig.get
    monkeypatch.setattr(native.qconfig, "get", lambda item: providers if item is cfg else read(item))
    monkeypatch.setattr(native.qconfig, "set", lambda *args, **kwargs: None)
    card = native.ProviderListSettingCard(QIcon(), cfg, default, "服务商")
    qtbot.addWidget(card)
    first, second = card.findChildren(native.ProviderItem)
    second.selected.emit(second)
    assert card._get_focus_item() is second

    for keyword, expected in (("current", first), ("other", second), ("hidden", first), ("", second)):
        card._search_bar.setText(keyword)
        card._search_timer.stop()
        card._apply_filter()
        assert card._get_focus_item() is expected
        assert card.findChildren(native.ProviderItem) == [first, second]
        assert card._group_headers[0].text().endswith("（1）" if keyword else "（2）")

    edits = QSignalSpy(card.showEditProviderCard)
    second.editButton.click()
    assert len(edits) == 1 and edits[0][0] == "two"


def test_reinstalled_provider_replaces_same_name_icon_in_all_views(qapp, monkeypatch):
    from PyQt5.QtGui import QColor, QIcon, QPixmap

    from plugins.qt_frontend.utils import provider_icons
    from plugins.qt_frontend.widgets.cards.settings import model_selector_card, provider_edit_web_card
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    def icon(color):
        pixmap = QPixmap(32, 32)
        pixmap.fill(QColor(color))
        return QIcon(pixmap)

    current = QIcon()
    monkeypatch.setattr(provider_icons, "get_provider_icon", lambda name: current)
    renderers = (provider_edit_web_card, model_selector_card, LLMSettingsCard)
    for view in renderers:
        assert view._provider_icon_uri("reloaded") == ""
    current = icon("red")
    red = [view._provider_icon_uri("reloaded") for view in renderers]
    assert all(value.startswith("data:image/png;base64,") for value in red)
    current = icon("blue")
    for previous, view in zip(red, renderers):
        assert view._provider_icon_uri("reloaded") != previous


@pytest.mark.parametrize("editor", [ProviderEditCard, ProviderEditWebCard])
def test_local_login_hook_delivers_once_and_cancels_on_dispose(local_provider, editor, qtbot):
    events = []
    page = SimpleNamespace(call_js=lambda *_: None, push_value=lambda *args: events.append(args))
    kwargs = {"embedded_page": page} if editor is ProviderEditWebCard else {}
    local_provider.capabilities["login_hook"] = lambda: {"api_key": "test-key", "info": "ok"}
    card = editor("saved-id", {"provider_name": "示例", "模型列表": ["one"]}, is_new=False, **kwargs)
    qtbot.addWidget(card)
    if editor is ProviderEditCard:
        assert not card.loginBtn.isHidden()
    with qtbot.waitSignal(card.loginSuccess, timeout=3000) as response:
        card._on_auto_login()
        assert card._login_running
    assert response.args == ["test-key", "ok"]
    assert not card._login_running
    if editor is ProviderEditCard:
        assert card.apiKeyEdit.text() == "test-key"
    else:
        assert events == [("pe:field:api_key", "test-key")]

    waiting, finished = Event(), Event()

    def cancelable(cancel_event):
        waiting.set()
        cancel_event.wait(5)
        finished.set()
        return {"api_key": "late"}

    local_provider.capabilities["login_hook"] = cancelable
    card._on_auto_login()
    assert waiting.wait(3)
    card.dispose()
    assert finished.wait(3)


@pytest.mark.parametrize("editor", [ProviderEditCard, ProviderEditWebCard])
@pytest.mark.parametrize("field", ["api_key", "api_url"])
def test_editing_connection_discards_queued_login(local_provider, qtbot, qapp, editor, field):
    page = SimpleNamespace(call_js=lambda *_: None, push_value=lambda *_: None)
    kwargs = {"embedded_page": page} if editor is ProviderEditWebCard else {}
    card = editor("示例", {"模型列表": ["original"]}, is_new=False, **kwargs)
    qtbot.addWidget(card)
    delivered = QSignalSpy(card.loginSuccess)
    card._login_running = True
    card._login_cancel = cancel = Event()
    _worker(card._do_login_thread, lambda: {"api_key": "late"}, card._login_generation)
    if editor is ProviderEditCard:
        if field == "api_key":
            card.apiKeyEdit.setText("edited")
        else:
            card.apiUrlCombo.setCurrentText("https://edited.invalid")
    else:
        card._write_value("pe:field:" + field, "edited")
    qapp.processEvents()
    assert cancel.is_set() and not card._login_running
    assert not delivered
    key = card.apiKeyEdit.text() if editor is ProviderEditCard else card._form["api_key"]
    assert key == ("edited" if field == "api_key" else "")


def test_native_switch_provider_does_not_copy_key(local_provider, qtbot):
    card = ProviderEditCard(is_new=True)
    qtbot.addWidget(card)
    card.apiKeyEdit.setText("previous")
    card._on_provider_changed("另一个服务商")
    assert card.apiKeyEdit.text() == ""


def test_native_save_waits_for_model_refresh(local_provider, qtbot):
    card = _native(qtbot)
    saved = QSignalSpy(card.saved)
    card._set_fetch_running(True)
    card._on_save()
    assert not saved
    card._set_fetch_running(False)
    card._on_save()
    assert len(saved) == 1


@pytest.mark.parametrize("action", ["pe:model:delete:a", 'pe:model:batch:delete:["a"]'])
def test_deleting_one_duplicate_preserves_the_remaining_switch(local_provider, qtbot, action):
    card = ProviderEditWebCard(
        "示例",
        {"模型列表": ["a", "a", "b"], "模型关闭列表": ["a"]},
        is_new=False,
        embedded_page=SimpleNamespace(call_js=lambda *_: None),
    )
    qtbot.addWidget(card)
    card._dispatch(action)
    assert card._models == ["a", "b"] and card._disabled == {"a"}
    card._dispatch(action)
    assert card._models == ["b"] and not card._disabled


@pytest.mark.parametrize("payload", ['"abc"', '{"a":1}', '["a", null]'])
def test_batch_delete_ignores_malformed_payload(local_provider, qtbot, payload):
    card = ProviderEditWebCard(
        "示例", {"模型列表": ["a", "b", "c"]}, is_new=False, embedded_page=SimpleNamespace(call_js=lambda *_: None)
    )
    qtbot.addWidget(card)
    card._dispatch("pe:model:batch:delete:" + payload)
    assert card._models == ["a", "b", "c"]
