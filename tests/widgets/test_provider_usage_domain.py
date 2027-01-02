"""Local subscription and request contract with no account or network dependency."""

from types import SimpleNamespace

from plugins.foundation.infra.dispatch import Channel
from plugins.foundation.services import provider_usage as usage
from plugins.qt_frontend.dependencies import provider_usage


def test_event_carries_only_meter_fields_and_release_is_idempotent(monkeypatch):
    channel = Channel()
    source = SimpleNamespace(coding_plan_ready=channel)
    monkeypatch.setattr(usage.UsageService, "get_instance", lambda: source)
    seen = []
    release = provider_usage.subscribe_plan(lambda *args: seen.append(args))
    channel.emit("demo", "cid", {"private": "drop", "weekly": {"percent": 42, "secret": "drop"}})
    release()
    release()
    assert not channel.has_listeners()
    assert seen == [("demo", "cid", {"weekly": {"percent": 42}})]


def test_real_balance_widget_ignores_other_provider_and_releases(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.balance_display import BalanceDisplay

    channel = Channel()
    source = SimpleNamespace(balance_ready=channel)
    monkeypatch.setattr(usage.UsageService, "get_instance", lambda: source)
    monkeypatch.setattr(usage, "supports_balance", lambda name: True)
    widget = BalanceDisplay()
    qtbot.addWidget(widget)
    widget.set_provider("demo", "cid")
    channel.emit("old", "cid", {"balance": 10})
    assert widget._balance is None
    channel.emit("demo", "cid", {"balance": 20, "currency": "¥", "private": "drop"})
    assert widget._balance == 20
    widget._disconnect_singleton_connections()
    assert not channel.has_listeners()


def test_reject_stale_or_locked_account_before_request(monkeypatch):
    from plugins.foundation.utils.config import Settings

    setting = SimpleNamespace(secrets_locked=False, llm_saved_providers=SimpleNamespace(
        value={"demo": {"provider_name": "new", "API_KEY": "synthetic"}}
    ))
    monkeypatch.setattr(Settings, "get_instance", lambda: setting)
    assert not provider_usage.request_plan("old", "demo")
    setting.secrets_locked = True
    assert not provider_usage.request_balance("new", "demo")



def test_bound_receiver_is_not_retained_by_service(monkeypatch):
    import gc
    from weakref import ref

    class Display:
        def update(self, *args):
            raise AssertionError("retired receiver")

    channel = Channel()
    source = SimpleNamespace(balance_ready=channel)
    monkeypatch.setattr(usage.UsageService, "get_instance", lambda: source)
    widget = Display()
    weak = ref(widget)
    release = provider_usage.subscribe_balance(widget.update)
    del widget
    gc.collect()
    assert weak() is None and not channel.has_listeners()
    release()
