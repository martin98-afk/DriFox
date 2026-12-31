"""用实际个人页验证统计重试、数量级和登录前后的操作。"""

from datetime import date
from threading import Event

import pytest
from PyQt5.QtCore import QPoint, Qt

pytestmark = pytest.mark.ui


def test_usage_retry_and_account_actions(ui_app, qtbot, monkeypatch, ui_capture):
    from plugins.qt_frontend.widgets.cards.settings.personal_info_page import PersonalInfoPage
    from plugins.storage_backend.utils import token_usage_stats

    calls = []
    release = Event()

    def load():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("暂时无法访问统计")
        release.wait(10)
        return {
            "days": {date.today().isoformat(): [100_000, 20_000]},
            "models": [["示例", 120_000, 100_000, 20_000]],
            "cache": {"read": 100_000, "write": 12_500, "uncached": 7_500},
        }

    monkeypatch.setattr(token_usage_stats, "load_daily_usage", load)
    page = PersonalInfoPage()
    qtbot.addWidget(page)
    monkeypatch.setattr(page.cfg.personal_cloud_connected, "value", False)
    page._logins = {"Gitee": False, "GitHub": True}
    page.resize(750, 800)
    page.show()
    qtbot.waitUntil(lambda: page._committed_height > 0 and not page._waiting_for_content, timeout=15000)

    def read(js):
        result = []
        page._view.runJavaScript(js, result.append)
        qtbot.waitUntil(lambda: bool(result))
        return result[0]

    def click(selector):
        x, y = read(
            f"""(() => {{
                const r = document.querySelector('{selector}').getBoundingClientRect();
                return [r.left + r.width / 2, r.top + r.height / 2];
            }})()"""
        )
        qtbot.mouseClick(page._view, Qt.LeftButton, pos=QPoint(round(x), round(y)))

    actions = """Array.from(document.querySelectorAll('[data-setting="cloud_sync"] button'))
        .filter(b => b.offsetWidth > 0).map(b => b.dataset.do)"""
    retry = "document.querySelector('.pi-retry')"
    try:
        qtbot.waitUntil(lambda: read(f"{retry}?.offsetWidth > 0"))
        assert read(actions) == ["github"]
        click(".pi-retry")
        qtbot.waitUntil(lambda: len(calls) == 2 and read(f"{retry}.disabled"))
        page.run_action("retryUsage")
        assert len(calls) == 2
    finally:
        release.set()
    qtbot.waitUntil(lambda: read("document.querySelector('.pi-foot-total').textContent") == "120K")
    assert read(f"{retry}.hidden")
    click(".pi-adv-toggle")
    qtbot.waitUntil(lambda: read("!document.querySelector('.pi-adv').hidden"))
    assert read("document.querySelector('.pi-adv-in').textContent") == "100K · 83%"
    assert read("document.querySelector('.pi-cache-write').textContent") == "12.5K"
    ui_capture(page, "personal-usage")
    page._on_usage_ready(None)
    qtbot.waitUntil(lambda: read(f"!{retry}.hidden"))
    assert read("document.querySelector('.pi-foot-total').textContent") == "120K"
    assert read("!document.querySelector('.pi-adv').hidden")
    ui_capture(page, "personal-retry")
    click(".pi-retry")
    qtbot.waitUntil(lambda: len(calls) == 3 and read(f"{retry}.hidden"))
    profile = page.snapshot()["values"]["profile"]
    page.call_js("updatePersonal", dict(profile, authorizing=True))
    qtbot.waitUntil(lambda: read(actions) == ["cancel"])
    page.call_js("updatePersonal", dict(profile, connected=True, status="syncing"))
    qtbot.waitUntil(lambda: read(actions) == ["sync", "disconnect"])
    assert read("document.querySelector('.pi-account-actions button').disabled")
    page.call_js("updatePersonal", dict(profile, connected=True, status="idle"))
    qtbot.waitUntil(lambda: read("!document.querySelector('.pi-account-actions button').disabled"))
