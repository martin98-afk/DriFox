"""个人信息页 Token 用量卡片：文档结构 + 后台聚合回填。"""


def test_personal_page_token_usage_card(qtbot, monkeypatch):
    import app.utils.token_usage_stats as stats
    from app.widgets.cards.settings.personal_info_page import PersonalInfoPage

    payload = {
        "start": "2025-12-21",
        "end": "2026-12-23",
        "days": {"2026-12-20": [1200, 300]},
        "models": [["claude-sonnet-4-5", 1500]],
    }
    monkeypatch.setattr("app.widgets.cards.settings.personal_info_page.login_available", lambda _: True)
    monkeypatch.setattr(stats, "load_daily_usage", lambda *a, **k: payload)

    page = PersonalInfoPage()
    qtbot.addWidget(page)
    doc = page.document()
    assert "pi-heat" in doc and "pi-nick-edit" in doc and "pi-nick-input" in doc
    assert "piNick" not in doc and "pi-form" not in doc
    assert "Token 用量" in doc
    qtbot.waitUntil(lambda: page.snapshot()["values"]["profile"]["tokenUsage"] is not None, timeout=5000)
    assert page.snapshot()["values"]["profile"]["tokenUsage"] == payload
