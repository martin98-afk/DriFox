"""个人信息页 Token 用量卡片：文档结构 + 后台聚合回填。"""


def test_personal_page_token_usage_card(qtbot, monkeypatch):
    import plugins.storage_backend.utils.token_usage_stats as stats
    from plugins.qt_frontend.widgets.cards.settings.personal_info_page import PersonalInfoPage

    payload = {
        "start": "2025-12-21",
        "end": "2026-12-23",
        "days": {"2026-12-20": [1200, 300]},
        "models": [["claude-sonnet-4-5", 1500]],
    }
    monkeypatch.setattr("plugins.integrations.sync.repository.login_available", lambda _: True)
    monkeypatch.setattr(stats, "load_daily_usage", lambda *a, **k: payload)

    page = PersonalInfoPage()
    qtbot.addWidget(page)
    doc = page.document()
    assert "pi-heat" in doc and "pi-nick-edit" in doc and "pi-nick-input" in doc
    assert "piNick" not in doc and "pi-form" not in doc
    assert "Token 用量" in doc
    qtbot.waitUntil(lambda: page.snapshot()["values"]["profile"]["tokenUsage"] is not None, timeout=5000)
    assert page.snapshot()["values"]["profile"]["tokenUsage"] == payload


def test_personal_token_heat_palette_uses_theme_scheme(monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings import web_settings_page as wsp
    from plugins.qt_frontend.widgets.cards.settings.web_pages import base, personal

    schema = {"sections": [{"rows": [{"type": "personal", "key": "profile"}]}]}
    monkeypatch.setattr(wsp, "_is_dark", lambda: False)
    assert 'data-scheme="light"' in wsp._document(schema, auto_connect=False)
    monkeypatch.setattr(wsp, "_is_dark", lambda: True)
    assert 'data-scheme="dark"' in wsp._document(schema, auto_connect=False)
    assert "getAttribute('data-scheme') === 'dark'" in personal.SCRIPT
    assert "heatLum" not in personal.SCRIPT
    assert "document.documentElement.setAttribute('data-scheme', scheme)" in base.SCRIPT


def test_personal_usage_reopens_without_duplicate_load_and_preserves_last_good_result(qtbot, monkeypatch):
    from PyQt5.QtGui import QShowEvent

    from plugins.storage_backend.utils import token_usage_stats
    from plugins.qt_frontend.widgets.cards.settings.personal_info_page import PersonalInfoPage

    payload = {"days": {"2026-12-20": [1200, 300]}, "cache": {"unknown": 1200}}
    calls = []

    def load():
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("暂时不可用")
        return payload

    monkeypatch.setattr(token_usage_stats, "load_daily_usage", load)
    monkeypatch.setattr("plugins.integrations.sync.repository.login_available", lambda _: True)
    page = PersonalInfoPage()
    qtbot.addWidget(page)
    page.snapshot()
    page.snapshot()
    qtbot.waitUntil(lambda: not page._usage_loading)
    assert len(calls) == 1 and page._token_usage == payload
    page.showEvent(QShowEvent())
    qtbot.waitUntil(lambda: not page._usage_loading)
    assert page._token_usage == dict(payload, stale=True)
    page.showEvent(QShowEvent())
    qtbot.waitUntil(lambda: not page._usage_loading)
    assert len(calls) == 3 and page._token_usage == payload
