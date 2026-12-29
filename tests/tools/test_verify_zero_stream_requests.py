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
