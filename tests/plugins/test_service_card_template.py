"""用真实 Qt 卡片、能力池、后台任务和卸载流程验证生成模板。"""

import asyncio
import json
import runpy
import threading

import pytest
from PyQt5 import sip

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.cli.plugin_contracts import check_plugin
from plugins.cli.service_card import service_card_template
from plugins.foundation.capabilities import execution, ui_core
from plugins.qt_frontend.dispatch import install_dispatcher
from tools.eol_guard import write_text_keep_eol as write

CID = "service.backend:ping"
NAME = "result-card"


@pytest.mark.parametrize("cid", [None, "session.read", "service.other:*", "service.result-card:ping", CID + "'"])
def test_card_requires_exact_external_service(cid):
    with pytest.raises(ValueError):
        service_card_template(NAME, cid)


@pytest.fixture
def page(qtbot, tmp_path):
    install_dispatcher()
    manifest, files, key = service_card_template(NAME, CID)
    assert key == NAME and manifest["capabilities"] == ["ui.slots", "task.background", CID]
    assert manifest["dependencies"] == {"plugins": {"backend": "*"}}
    path = tmp_path / NAME
    entry = path / "ui/__init__.py"
    entry.parent.mkdir(parents=True)
    (path / ".drifox-plugin").mkdir()
    write(entry, files["ui/__init__.py"])
    write(path / ".drifox-plugin/plugin.json", json.dumps(manifest))
    report = check_plugin(path, {})
    assert report["ok"] and not report["warnings"], report
    registered = {}
    runpy.run_path(str(entry))["register_ui"]({"ui.slots": lambda op, **kw: registered.update(kw)})
    assert registered["slot"] == "card:floating"
    reg = CapabilityRegistry()
    reg.register("task.background", ui_core._task_background, surface="ui")
    pool = reg.build_pool(plugin=NAME, surface="ui", host=None, declared=manifest["capabilities"])
    backend = reg.build_pool(plugin="backend", surface="ui", host=None, declared={CID})
    card = registered["widget_class"]()
    card.set_context_provider(lambda: {"capabilities": pool})
    try:
        yield card, reg, backend
    finally:
        if not sip.isdeleted(card):
            sip.delete(card)
        reg.clear()


def test_sync_service_called_off_ui_thread(page, qtbot):
    card, _, backend = page

    def sync():
        assert threading.current_thread() is not threading.main_thread()
        return "pong"

    backend.provide(CID, sync)
    card.button.click()
    qtbot.waitUntil(card.button.isEnabled)
    assert json.loads(card.output.toPlainText()) == "pong"


def test_card_refresh_failure_recovery_and_bounded_result(page, qtbot):
    card, _, backend = page
    assert card.minimumSizeHint().width() <= 300
    card.button.click()
    assert card.button.text() == "重试"

    async def broken():
        raise ValueError("private-error")

    remove = backend.provide(CID, broken)
    card.button.click()
    qtbot.waitUntil(card.button.isEnabled)
    assert card.button.text() == "重试" and "private-error" not in card.status.text()
    remove()

    async def good():
        assert threading.current_thread() is not threading.main_thread()
        return {"result": "<strong>示例</strong>" + "x" * 10000}

    backend.provide(CID, good)
    card.button.click()
    qtbot.waitUntil(card.button.isEnabled)
    text = card.output.toPlainText()
    assert "<strong>示例</strong>" in text and len(text) < 8300
    assert card.button.text() == "刷新"


@pytest.mark.parametrize("reason", ["destroy", "reload", "replace"])
def test_late_result_is_not_delivered(page, qtbot, reason):
    card, reg, backend = page
    entered, finish = threading.Event(), threading.Event()

    async def slow():
        entered.set()
        while not finish.is_set():
            await asyncio.sleep(0.002)
        return "stale"

    remove = backend.provide(CID, slow)
    try:
        card.button.click()
        qtbot.waitUntil(entered.is_set)
        assert not card.button.isEnabled()
        if reason == "destroy":
            sip.delete(card)
        elif reason == "reload":
            reg.release_plugin(NAME, surface="ui")
        else:
            remove()
            backend.provide(CID, slow)
    finally:
        finish.set()
    qtbot.waitUntil(lambda: all(item["outstanding"] == 0 for item in execution.snapshot(NAME)))
    if reason != "destroy":
        assert not card.output.toPlainText()
    if reason == "replace":
        assert card.button.isEnabled()
