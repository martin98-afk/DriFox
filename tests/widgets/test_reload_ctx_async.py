"""验证历史元信息和圆环统计的后台线程边界、单飞和信号回传。"""

import ast
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QObject, QThreadPool, pyqtSignal, pyqtSlot

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from tests.main_window_source import method_node as _get_method

SRC = Path("plugins/qt_frontend/main_widget.py").read_text(encoding="utf-8")


def test_restore_meta_no_direct_snapshot_call():
    fn = _get_method("_restore_meta_from_batch")
    assert fn is not None, "_restore_meta_from_batch 必须存在"
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr != "get_context_usage_snapshot", (
                "_restore_meta_from_batch 不得直调 get_context_usage_snapshot"
                "（project_for_ui 8 层 tier + 全量 token 估算，长会话实测 500ms+），"
                "改走 _kick_reload_ctx_snapshot 后台化"
            )


def test_reload_ctx_signal_wired():
    assert "_reload_ctx_ready = pyqtSignal(int, str, object, str)" in SRC, (
        "缺少 _reload_ctx_ready 信号声明"
    )
    assert "self._reload_ctx_ready.connect(self._on_reload_ctx_ready)" in SRC, (
        "缺少 _reload_ctx_ready → _on_reload_ctx_ready 连接"
    )


class _HistoryHost(QObject):
    _reload_ctx_ready = pyqtSignal(int, str, object, str)
    _kick_reload_ctx_snapshot = OpenAIChatToolWindow._kick_reload_ctx_snapshot

    def _get_current_model_config(self):
        return {"model": "chosen"}

    @pyqtSlot(int, str, object, str)
    def receive(self, gen, sid, result, error):
        self.received.append((threading.get_ident(), gen, sid, result, error))


@pytest.mark.parametrize("fail", [False, True])
def test_reload_computes_off_thread_and_returns_one_result_to_ui(qtbot, fail):
    host = _HistoryHost()
    main = threading.get_ident()
    host.received = []
    host._reload_ctx_ready.connect(host.receive)
    host._gen_thread_pool = QThreadPool(host)
    calls = []
    session = SimpleNamespace(last_api_prompt_tokens=55, last_api_message_count=3, last_api_prompt_from_usage=False)

    def compute(source, config, **options):
        calls.append((threading.get_ident(), source, config, options))
        if fail:
            raise ValueError("unavailable")
        return {"used_tokens": 55}

    host.backend = SimpleNamespace(get_context_usage_snapshot=compute)
    host._kick_reload_ctx_snapshot(session, "s1")
    host._kick_reload_ctx_snapshot(session, "s1")
    qtbot.waitUntil(lambda: len(host.received) == 1)
    assert host._gen_thread_pool.waitForDone(2000)
    assert len(calls) == 1
    worker, source, config, options = calls[0]
    assert worker != main and source is session and config == {"model": "chosen"}
    assert options == {"api_prompt_tokens": 55, "api_message_count": 3, "from_api": False}
    assert host.received == [(main, 1, "s1", None if fail else {"used_tokens": 55}, "unavailable" if fail else "")]
    assert "get_context_usage_snapshot" not in ast.dump(_get_method("_on_reload_ctx_ready"))


def test_unscheduled_history_snapshot_releases_inflight_guard(qapp):
    host = _HistoryHost()
    host.received = []
    host._reload_ctx_ready.connect(host.receive)
    host._gen_thread_pool = Mock()
    host._gen_thread_pool.start.side_effect = RuntimeError("pool closed")
    host.backend = Mock()
    host._kick_reload_ctx_snapshot(SimpleNamespace(), "s1")
    assert host.received == [(threading.get_ident(), 1, "s1", None, "pool closed")]


def test_kick_has_inflight_guard():
    kick = _get_method("_kick_reload_ctx_snapshot")
    assert kick is not None
    assert "_reload_ctx_inflight_sid" in ast.dump(kick), (
        "_kick_reload_ctx_snapshot 必须带单飞守卫（inflight 同会话不重复派发）"
    )
