"""桌面图片从附件编码、会话构建到三种请求的路径与内容配对。"""

import base64
import json
from copy import deepcopy
from html import escape
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from PyQt5.QtGui import QImage

from plugins.context_pipeline.core.context.builder import ContextBudgetAllocator
from plugins.context_pipeline.core.context.pipeline import ContextPipeline
from plugins.model_backend.inference.model_exchange import ModelExchange
from plugins.model_backend.registries.serializer_registry import SerializerRegistry
from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin
from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.message_content import messages_to_api, messages_to_responses_input
from plugins.storage_backend.store.session_repository import revive_vision_image_refs
from tests.core.test_model_request_control import config, protocols as protocols


def _send(messages, root, responses):
    # Chat 先生成轻量缓存再恢复图片，Responses 先在发送副本恢复，再转为 input_image。
    if responses:
        restored = revive_vision_image_refs(deepcopy(messages), root, max_total_bytes=1024**2)
        return messages_to_responses_input(restored)[0][-1]["content"]
    return revive_vision_image_refs(messages_to_api(messages), root, max_total_bytes=1024**2)[-1]["content"]


@pytest.fixture(params=["", "比较两张图"])
def desktop_images(tmp_path, monkeypatch, request):
    prompt = request.param
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    paths = []
    for folder, color in (("图 A", 0xFFFF0000), ("图&B", 0xFF00FF00)):
        path = tmp_path / folder / "demo.png"
        path.parent.mkdir()
        image = QImage(8, 8, QImage.Format_RGB32)
        image.fill(color)
        assert image.save(str(path))
        paths.append(str(path))

    host = AttachmentInputMixin()
    text, media = host._prepare_attachments(prompt, paths, True)
    content = host._encode_image_attachments_to_multimodal(text, media, "vision", session_id="test")
    session = ChatSession()
    session.add_user_message(content, _image_attachments=media, _input_attachments=paths)
    before = deepcopy(session.messages)
    manager = SimpleNamespace(get_agent_system_prompt=lambda *a, **kw: "system")
    builder = ContextBudgetAllocator(manager, pipeline=ContextPipeline())
    messages = builder.build_messages(session, {"supports_vision": True})
    return prompt, paths, session, before, messages


@pytest.mark.parametrize("responses", [False, True])
def test_desktop_images_keep_distinct_paths_and_bytes(tmp_path, desktop_images, responses):
    prompt, paths, session, before, messages = desktop_images
    parts = _send(messages, tmp_path, responses)
    assert parts == _send(messages, tmp_path, responses)
    assert session.messages == before
    assert all("<image " not in block.get("text", "") for block in messages[-1]["content"])

    text_type = "input_text" if responses else "text"
    expected = [{"type": text_type, "text": prompt}] if prompt else []
    for number, path in enumerate(paths, 1):
        title = f'<image name=[Image #{number}] path="{escape(path)}">'
        url = "data:image/png;base64," + base64.b64encode(Path(path).read_bytes()).decode()
        expected.append({"type": text_type, "text": title})
        expected.append(
            {"type": "input_image", "image_url": url} if responses else {"type": "image_url", "image_url": {"url": url}}
        )
        expected.append({"type": text_type, "text": "</image>"})
    assert parts == expected


@pytest.mark.parametrize("cache", [False, True])
def test_anthropic_image_paths_on_wire(desktop_images, protocols, monkeypatch, cache):
    """经过模型服务和原生 Messages 传输器，仅在 HTTP 出口截取最终请求。"""
    prompt, paths, session, before, messages = desktop_images
    serializers = SerializerRegistry()
    monkeypatch.setattr(SerializerRegistry, "get_instance", staticmethod(lambda: serializers))
    import_module("plugins.system-serializers.serializers.openai").register(
        {"model.serializer.register": serializers.register}
    )
    requests = []

    def capture(_transport, request):
        requests.append((request.url.path, json.loads(request.read())))
        return httpx.Response(
            200, content=b'data: {"type":"message_stop"}\n\n', headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", capture)
    cfg = {**config("anthropic_messages"), "supports_vision": True, "提示缓存": cache}
    worker = ModelExchange(messages, [], cfg, session_id="test")
    try:
        worker._make_api_call(messages, use_cache=False)
    finally:
        worker._close_http_client()
    [(endpoint, body)] = requests
    assert endpoint == "/v1/messages"
    assert session.messages == before
    parts = body["messages"][-1]["content"]
    assert bool(parts[-1].get("cache_control")) == cache
    if prompt:
        assert parts[0] == {"type": "text", "text": prompt}
        parts = parts[1:]
    assert len(parts) == 3 * len(paths)
    for index, path in enumerate(paths):
        start, image, end = parts[index * 3 : index * 3 + 3]
        assert start == {"type": "text", "text": f'<image name=[Image #{index + 1}] path="{escape(path)}">'}
        assert image["type"] == "image"
        source = image["source"]
        assert source["type"] == "base64" and source["media_type"] == "image/png"
        assert base64.b64decode(source["data"]) == Path(path).read_bytes()
        assert end["type"] == "text" and end["text"] == "</image>"


@pytest.mark.parametrize("responses", [False, True])
def test_failed_image_and_video_frames_do_not_shift_paths(tmp_path, responses):
    paths = [str(tmp_path / name) for name in ("片段.mp4", "missing.png", "ok.svg")]
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,QQ=="}}
    content = [
        {"type": "text", "text": "[该媒体附件解码失败，未传入内容]"},
        image,
        {"type": "text", "text": "[视频采样：按时间顺序的 2 帧，不含音频]"},
        image,
        image,
    ]
    parts = _send([{"role": "user", "content": content, "_image_attachments": paths}], tmp_path, responses)
    labels = [p["text"] for p in parts if p.get("text", "").startswith("<image ")]
    assert labels == [f'<image name=[Image #2] path="{escape(paths[2])}">']
    assert len(parts) == len(content) + 2


def test_skip_unmatched_images_and_nonvisual_requests(tmp_path):
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,QQ=="}}
    message = {"role": "user", "content": [image], "_input_attachments": ["private.png"]}
    for paths in ([], ["one.png", "two.png"], ["clip.mp4"]):
        message["_image_attachments"] = paths
        assert _send([message], tmp_path, False) == [image]
        assert len(_send([message], tmp_path, True)) == 1
    message["_image_attachments"] = ["private.png"]
    assert messages_to_api([message], supports_vision=False)[0]["content"] == "[图片]"
    assert messages_to_responses_input([message], supports_vision=False)[0][0]["content"] == [
        {"type": "input_text", "text": "[图片]"}
    ]
