"""六张不同的图片经过 Fox、模型服务和 SDK，HTTP 出口模拟四次工具调用与最终回答。"""

import base64
import hashlib
import json
import time
from collections import OrderedDict
from importlib import import_module
from io import BytesIO

import httpx
import pytest
from PIL import Image

from plugins.model_backend.inference import turn_transport
from plugins.model_backend.registries.serializer_registry import SerializerRegistry
from plugins.storage_backend.utils import image_utils
from tests.core.test_model_request_control import config, protocols as protocols
from tests.core.test_turn_transport import SETTINGS, _sse
from tests.runtime_probe import drive, model_probe

pytestmark = pytest.mark.perf


@pytest.mark.parametrize(
    "image_kib, size, auto", [(128, (1024, 768), True), (0, (512, 382), False), (0, (512, 382), True)]
)
def test_six_images_across_tools(protocols, monkeypatch, tmp_path, image_kib, size, auto):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(image_utils, "_COMPRESS_CACHE", OrderedDict())
    monkeypatch.setattr(
        turn_transport,
        "_settings",
        lambda: dict(SETTINGS, image_kib=image_kib, smart_batch_images=auto, warm_connections=False),
    )
    registry = SerializerRegistry()
    import_module("plugins.system-serializers.serializers.openai").register(
        {"model.serializer.register": registry.register}
    )
    monkeypatch.setattr(SerializerRegistry, "get_instance", staticmethod(lambda: registry))
    folder = tmp_path / "screenshots" / "persisted" / "loop"
    folder.mkdir(parents=True)
    parts = [{"type": "text", "text": "Compare the six images"}]
    originals = []
    for i in range(6):
        path = folder / f"{i}.png"
        with Image.new("RGB", size, (25 * i, 50, 90)) as image:
            image.save(path, compress_level=0)
        if not image_kib:
            originals.append(path.read_bytes())
        ref = dict(session_id="loop", file=path.name, meta="image/png")
        parts.append({"type": "image_ref", "image_ref": ref})
    messages = [{"role": "user", "content": parts}]
    cfg = dict(config("openai_chat"), 声明_支持图像=True, API_URL="http://127.0.0.1:1/v1")
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    model = model_probe(messages, messages, cfg, tools, session_id="loop")
    owner = model._owner
    owner.runtime_temporary = True
    owner._invoke = lambda cid, name, args: dict(ok=True, content=f"fact-{args['index']}")
    errors, replies, payloads, encodes, arrivals = [], [], [], [], []
    owner.error_occurred.connect(errors.append, mode="direct")
    owner.finished_with_content.connect(replies.append, mode="direct")
    method = "_compress_impl" if image_kib else "_batch_jpeg"
    compress = getattr(image_utils, method)

    def counted(uri, *args):
        encodes.append(len(uri))
        return compress(uri, *args)

    def serve(_transport, request):
        arrivals.append(time.perf_counter())
        history = json.loads(request.content)["messages"]
        n = len(payloads)
        assert [m["content"] for m in history if m["role"] == "tool"] == [f"fact-{i}" for i in range(n)]
        urls = [
            p["image_url"]["url"]
            for m in history
            if isinstance(m.get("content"), list)
            for p in m["content"]
            if p["type"] == "image_url"
        ]
        payloads.append(urls)
        if n == 4:
            choice = dict(index=0, delta={"content": "checked"}, finish_reason="stop")
        else:
            fn = dict(name="lookup", arguments=json.dumps({"index": n}))
            calls = [dict(index=0, id=f"c{n}", type="function", function=fn)]
            choice = dict(index=0, delta={"tool_calls": calls}, finish_reason="tool_calls")
        return _sse({"choices": [choice]})

    monkeypatch.setattr(image_utils, method, counted)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", serve)
    start = time.perf_counter()
    drive(model)
    end = time.perf_counter()
    assert not errors and replies == ["checked"]
    assert len(payloads) == 5 and all(batch == payloads[0] for batch in payloads)
    assert len(set(payloads[0])) == 6
    for i, url in enumerate(payloads[0]):
        raw = base64.b64decode(url.split(",")[1])
        if not auto:
            assert raw == originals[i]
        elif not image_kib:
            assert url.startswith("data:image/jpeg;base64,") and len(raw) < len(originals[i]) * 0.7
        with Image.open(BytesIO(raw)) as image:
            assert abs(image.getpixel((0, 0))[0] - i * 25) <= 3
    print(
        "IMAGE_LOOP",
        dict(
            total_ms=round((end - start) * 1000, 1),
            after_first_ms=round((end - arrivals[0]) * 1000, 1),
            encodes=len(encodes),
            image_kib=image_kib,
            auto=auto,
            image_uri_bytes=[sum(map(len, batch)) for batch in payloads],
            digest=hashlib.sha256(json.dumps(payloads).encode()).hexdigest()[:16],
        ),
    )
    assert len(encodes) == (6 if image_kib or auto else 0)
