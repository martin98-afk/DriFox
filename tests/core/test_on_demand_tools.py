"""主动发起查询才披露；兼容存量设置，不调用推选模型。"""

import json
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.foundation.utils.config import Settings
from tests.core.tool_discovery_fixtures import _ssh, _worker, lab as lab


@pytest.mark.parametrize("mode", ["fast", "auto", "precise", "deep"])
def test_only_explicit_queries_disclose_tools(lab, mode, tmp_path):
    cfg = Settings.get_instance()
    cfg.tool_selection = SimpleNamespace(value=mode)
    cfg.tool_selection_model = SimpleNamespace(value="legacy")
    _ssh(lab)
    worker, events = _worker(lab, "连接下110服务器")
    before = json.dumps(worker.tools)
    assert "ssh_connect" not in before
    notes = []
    events.before_request(worker, notes)
    assert not notes and not hasattr(events, "selection") and not hasattr(events, "steering")
    worker._append_to_api_cache.assert_not_called()
    page = lab.search("SSH 连接")
    assert "ssh_connect" in page and "★" not in page
    assert not lab.calls and json.dumps(worker.tools) == before
    assert lab.call("ssh_list_connections").success
    lab.turn()
    assert lab.search("SSH 连接") == page
    lab.denied.add("ssh_connect")
    assert "ssh_connect" not in lab.search("SSH 连接")
    assert not list(tmp_path.rglob("*.db"))


def test_legacy_checks_and_experience_never_start_another_workflow(lab):
    lab.add("inventory", "查询库存")
    params = lab.reg.get("tool_search").schema["function"]["parameters"]["properties"]
    assert set(params["mode"]["enum"]) == {"search", "discover", "list"}
    for key, value in (("checks", ["contains:42"]), ("experience_id", "sample")):
        assert key not in params
        assert not lab.call("tool_search", queries=["库存"], **{key: value}).success
    assert not lab.calls


def test_title_ignores_old_tool_queries_between_requests(lab, monkeypatch):
    lab.add("receipts", "查询发票")
    lab.add("hidden", "查询发票")
    worker, events = _worker(lab)
    messages = []
    events.before_request(worker, messages)
    assert not messages
    title = import_module("plugins.system-title-generator.ui.generator")
    complete = Mock(
        return_value=json.dumps({"topic_summary": "处理票据", "tool_queries": ["查询发票", "bad-instruction-xyz", 42]})
    )
    ctrl = title._TitleController({"model.complete": complete})
    emitted = Mock()
    monkeypatch.setattr(ctrl, "_emit", emitted)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(ctrl._generate, "window", events.sid, worker.session_messages, "fallback", "title-model").result()
    assert complete.call_count == 1 and "tool_queries" not in complete.call_args.args[0]
    emitted.assert_called_once_with("window", "sid", "处理票据")
    lab.denied.add("hidden")
    events.before_request(worker, messages)
    events.before_request(worker, messages)
    assert not messages and not lab.calls
    worker._append_to_api_cache.assert_not_called()
    assert "receipts" not in str(worker.session_messages)
