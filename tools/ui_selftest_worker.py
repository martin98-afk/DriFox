"""仅由后台自测子进程显式加载，逐项落盘供宿主读取。"""

import json
import os
from pathlib import Path

import pytest

from tools.eol_guard import write_text_keep_eol
from tools.ui_selftest import CASES

OUTPUT = Path(os.environ["DRIFOX_SELFTEST_OUTPUT"])
KEYS = {"tests/ui/" + spec: key for key, (_, spec) in CASES.items()}


@pytest.fixture(scope="session", autouse=True)
def _offline_window():
    from unittest.mock import patch

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    with patch.object(OpenAIChatToolWindow, "_start_models_dev_sync", lambda self: None):
        yield


@pytest.fixture(autouse=True)
def _prepare_window(ui_app, qtbot, monkeypatch):
    from PyQt5.QtWidgets import QApplication

    assert QApplication.platformName() == "offscreen"
    assert ui_app["data_dir"].resolve().is_relative_to(Path.home().resolve())
    window = ui_app["chat_window"]
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(window, "_update_branch", lambda: None)
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    ui_app["tm"].resize(1200, 800)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    key = KEYS.get(item.nodeid)
    if not key or (report.when != "call" and report.passed):
        return
    row = {"status": "passed" if report.passed else "failed", "ms": round(report.duration * 1000)}
    if not report.passed:
        row["error"] = report.longreprtext[-2000:] or "用例未执行"
    if ctx := item.funcargs.get("ui_app"):
        from tools.ui_driver import screenshot

        target = OUTPUT / f"{key}.png"
        if not target.exists() and report.when == "call":
            data = screenshot(ctx["tm"])
            if data:
                target.write_bytes(data)
    tmp = OUTPUT / f"{key}.tmp"
    write_text_keep_eol(tmp, json.dumps(row, ensure_ascii=False))
    tmp.replace(OUTPUT / f"{key}.json")
