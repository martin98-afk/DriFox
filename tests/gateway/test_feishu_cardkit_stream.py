# -*- coding: utf-8 -*-
"""用本机已安装的飞书适配器验证 CardKit 数据流。仅替换网络调用，不登录飞书。"""

import asyncio
import io
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SOURCE = os.environ.get("DRIFOX_COMMUNITY_SOURCE")
_PLUGIN = (Path(_SOURCE).expanduser() if _SOURCE else _REPO_ROOT / ".drifox") / "plugins" / "gateway-feishu"
# 新版 IM 适配器使用 services 入口，保留对旧版 gateways 目录的验证。
_ADAPTER_FILE = _PLUGIN / "services" / "feishu.py"
if not _ADAPTER_FILE.is_file():
    _ADAPTER_FILE = _PLUGIN / "gateways" / "feishu.py"


def _plugin_has_cardkit() -> bool:
    try:
        return _ADAPTER_FILE.exists() and "def start_stream" in _ADAPTER_FILE.read_text(encoding="utf-8")
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _plugin_has_cardkit(),
    reason="gateway-feishu 当前版本未实现 CardKit 流式（插件在 .drifox/，不入库）",
)


def load_adapter_cls():
    import importlib.util

    from plugins.extension_host.loaders import legacy_sdk
    from plugins.foundation.utils import app_paths

    # 已安装插件的旧 SDK 由扩展宿主按目录绑定，不污染解释器的全局导入。
    spec = importlib.util.spec_from_file_location("feishu_mod", _ADAPTER_FILE)
    mod = importlib.util.module_from_spec(spec)
    folder = _PLUGIN
    with patch.object(app_paths, "get_app_data_dir", return_value=str(folder.parent.parent)):
        legacy_sdk.bind_imports(mod, folder)
        try:
            spec.loader.exec_module(mod)
        finally:
            legacy_sdk.release(folder.name)
    return mod.FeishuAdapter


def make_adapter():
    cls = load_adapter_cls()
    adapter = cls.__new__(cls)  # 跳过 BasePlatformAdapter.__init__
    adapter._stream_states = {}
    adapter._token = "tok"
    adapter._token_expiry = float("inf")
    adapter._http_client = None
    return adapter


def test_supports_streaming():
    a = make_adapter()
    assert a.supports_streaming("c1") is True


def test_start_stream_happy_path():
    a = make_adapter()
    calls = []

    async def fake_req(method, endpoint, payload):
        calls.append((method, endpoint.split("?")[0], payload))
        if endpoint.startswith("cardkit/v1/cards") and method == "POST":
            return {"code": 0, "data": {"card_id": "card123"}}
        return {"code": 0}

    a._api_request = fake_req
    key = asyncio.run(a.start_stream("c1"))
    assert key == "cardkit:card123", key
    assert a._stream_states["c1"]["sequence"] == 1  # 开流消耗 1 次
    assert calls[0][1] == "cardkit/v1/cards"
    assert calls[1][1] == "im/v1/messages"
    sent = calls[1][2]
    assert sent["msg_type"] == "interactive"
    assert json.loads(sent["content"]) == {"type": "card", "data": {"card_id": "card123"}}
    assert json.loads(calls[2][2]["settings"]) == {
        "config": {"streaming_mode": True, "update_multi": True}
    }


def test_start_stream_failure_returns_none():
    a = make_adapter()

    async def fake_req(method, endpoint, payload):
        raise RuntimeError("perm denied")

    a._api_request = fake_req
    assert asyncio.run(a.start_stream("c1")) is None
    assert "c1" not in a._stream_states


def test_update_and_finish_stream():
    a = make_adapter()
    a._stream_states["c1"] = {"card_id": "card123", "sequence": 1}
    bodies = []

    async def fake_req(method, endpoint, payload):
        bodies.append((method, endpoint, payload))
        return {"code": 0}

    a._api_request = fake_req
    assert asyncio.run(a.update_stream("c1", "部分内容")) is True
    assert bodies[-1][0] == "PUT"  # 元素内容接口只收 PUT（POST 返回 404）
    assert bodies[-1][1].endswith("/elements/stream_md/content")
    assert bodies[-1][2]["content"] == "部分内容"
    assert bodies[-1][2]["sequence"] == 2

    result = asyncio.run(a.finish_stream("c1", "# 标题\n最终全文"))
    assert result.success is True
    assert bodies[-2][0] == "PUT"
    assert bodies[-2][2]["content"].startswith("# 标题")
    assert bodies[-1][0] == "PATCH"
    assert bodies[-1][1].endswith("/settings")
    # settings 必须是 JSON 字符串且内容包在 config 段（传裸对象报 9499）
    assert json.loads(bodies[-1][2]["settings"]) == {
        "config": {"streaming_mode": False, "update_multi": True}
    }
    assert bodies[-1][2]["sequence"] == 4
    assert "c1" not in a._stream_states  # 状态已清理


def test_update_stream_circuit_breaker():
    a = make_adapter()
    a._stream_states["c1"] = {"card_id": "card123", "sequence": 0, "failed": True}
    assert asyncio.run(a.update_stream("c1", "x")) is False


def test_finish_stream_unknown_key():
    a = make_adapter()
    r = asyncio.run(a.finish_stream("nope", "x"))
    assert r.success is False


def test_sequence_strictly_increasing():
    a = make_adapter()
    seqs = []

    async def fake_req(method, endpoint, payload):
        if "sequence" in payload:
            seqs.append(payload.get("sequence"))
        return {"code": 0, "data": {"card_id": "c"}} if method == "POST" else {"code": 0}

    a._api_request = fake_req
    asyncio.run(a.start_stream("c1"))
    for i in range(3):
        asyncio.run(a.update_stream("c1", f"s{i}"))
    asyncio.run(a.finish_stream("c1", "done"))
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), seqs


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"OK   {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    print(f"{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
