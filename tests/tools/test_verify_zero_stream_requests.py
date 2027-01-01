"""回环验收只排除具有完整续写器特征的请求，重复对话仍须失败。"""

import json
import runpy
import time
from contextlib import nullcontext
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from tools import fake_llm
from tools.verify_zero_stream import loopback

_ROOT = Path(__file__).resolve().parents[2]


def _send(root, messages, **options):
    config = json.loads((root / "data/app.config").read_bytes())
    address = urlparse(config["LLM"]["SavedProviders"]["fake"]["API_URL"])
    client = HTTPConnection(address.hostname, address.port, timeout=3)
    try:
        body = json.dumps({"messages": messages, "stream": True, **options}).encode()
        client.request("POST", "/v1/chat/completions", body)
        response = client.getresponse()
        data = response.read()
        assert response.status == 200
        if options.get("stream", True):
            assert b"[DONE]" in data
    finally:
        client.close()


@pytest.mark.parametrize("extra", [None, "conversation", "nonstream"])
def test_only_predictions_skip_turn_counter(tmp_path, monkeypatch, extra):
    monkeypatch.setattr(fake_llm, "time", SimpleNamespace(time=time.time, sleep=lambda _: None))
    predictor = runpy.run_path(str(_ROOT / "plugins/system-follow-up/ui/prediction.py"))
    question = {"role": "user", "content": "检查保存结果"}
    prediction = [
        {"role": "system", "content": predictor["SYSTEM"]},
        question,
        {"role": "assistant", "content": "已保存"},
        {"role": "user", "content": predictor["PROMPT"]},
    ]
    (tmp_path / "tools").mkdir()
    with pytest.raises(AssertionError, match="chat/completions") if extra else nullcontext():
        with loopback(_ROOT, tmp_path):
            _send(tmp_path, [question])
            _send(tmp_path, prediction)
            assert not (tmp_path / "both-started").exists()
            _send(tmp_path, [question])
            _send(tmp_path, prediction)
            assert (tmp_path / "both-started").exists() and not (tmp_path / "third-started").exists()
            _send(tmp_path, [question])
            assert (tmp_path / "third-started").exists()
            if extra == "conversation":
                _send(tmp_path, prediction, tools=[{"type": "function"}])
            if extra == "nonstream":
                _send(tmp_path, [question], stream=False)


def test_packaged_probe_only_changes_the_worker_entry_in_the_copy(tmp_path):
    from tools.eol_guard import write_text_keep_eol
    from tools.verify_packaged_reload import _prepare_backend_probe

    target = Path("plugins/backend_host/services/__init__.py")
    entry = tmp_path / target
    entry.parent.mkdir(parents=True)
    source = (_ROOT / target).read_text(encoding="utf-8")
    write_text_keep_eol(entry, source)
    _prepare_backend_probe(_ROOT, tmp_path)
    assert "from ._verify_bridge import BridgePool as ProcessPool" in entry.read_text(encoding="utf-8")
    assert entry.with_name("_verify_bridge.py").read_bytes() == (_ROOT / "tools/verify_zero_bridge.py").read_bytes()
    assert (_ROOT / target).read_text(encoding="utf-8") == source
    with pytest.raises(RuntimeError, match="唯一的后台进程入口"):
        _prepare_backend_probe(_ROOT, tmp_path)


@pytest.mark.parametrize("after", ["已收到后缀", "丢失前缀"])
def test_worker_stream_probe_checks_the_same_handle_and_its_text(monkeypatch, after):
    import sys

    from tools import verify_zero_bridge as probe

    class Original:
        LIVE_SCHEMA = 1

    class Migrated:
        LIVE_SCHEMA = 2
        _segments = {}

    worker = object.__new__(probe.BridgePool)
    runtime = SimpleNamespace(SessionStream=Original, __file__=__file__)
    handle = SimpleNamespace(_value=Original(), invoke=lambda name: {"text": "已收到"})
    monkeypatch.setitem(sys.modules, "plugins.session_backend.core.conversation.runtime", runtime)
    monkeypatch.setattr(probe, "_sources", {Path(__file__).resolve()})
    monkeypatch.setattr(probe, "managed", SimpleNamespace(_handles=[handle]))
    assert worker.receive("verify_stream_begin")
    assert not worker.receive("verify_stream_migrated")
    runtime.SessionStream = Migrated
    handle._value = Migrated()
    handle.invoke = lambda name: {"text": after}
    if after.startswith("已收到"):
        assert worker.receive("verify_stream_migrated")
        assert not worker._pinned
    else:
        with pytest.raises(AssertionError):
            worker.receive("verify_stream_migrated")
