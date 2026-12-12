"""真实 read → 卡片展示投影 → 网页及原生视图。"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QPushButton

from app.core.conversation.message_content import content_to_markdown, ensure_content_blocks, make_tool_result_block
from app.plugins.contracts.message_layout import layout_items
from app.plugins.loaders.plugin_tool_loader import _PluginRegistryProxy
from app.tools.registry import ToolRegistry
from app.widgets.render.block_render import render_block
from app.widgets.render.blocks import RenderCtx
from app.widgets.render_helpers import prepare_inline_image


@pytest.fixture
def image_result(tmp_path, qapp, monkeypatch):
    registry = ToolRegistry()
    src = Path(__file__).parents[2] / "plugins/system-core/tools/file_tools.py"
    spec = importlib.util.spec_from_file_location("test_image_files", src)
    files = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(files)
    files.register(_PluginRegistryProxy(registry, "system-core"))
    live = ToolRegistry.get_instance()
    get = live.get
    monkeypatch.setattr(live, "get", lambda name: registry.get("read") if name == "read" else get(name))
    path = tmp_path / "山 & 海 #1.png"
    image = QImage(640, 360, QImage.Format_RGB32)
    image.fill(Qt.red)
    assert image.save(str(path))
    args = {"path": path.name}
    result = files._read_impl({"workdir": str(tmp_path)}, **args)
    assert result.image_data
    block = make_tool_result_block("read", args, result.content, True, "call_img")
    return block, SimpleNamespace(_get_current_workdir=lambda: str(tmp_path)), path


def test_render_live_and_reopen(image_result):
    block, host, path = image_result
    original = content_to_markdown([block])
    for streaming in (True, False):
        block = ensure_content_blocks([block])[0]
        prepare_inline_image(block, host)
        assert content_to_markdown([block]) == original
        result = render_block(block, RenderCtx(compact=True, streaming=streaming, lazy_body=True), True)
        assert result.home == "content"
        assert path.as_uri() in result.html
        assert "640 × 360" in result.html
        assert "tool-image-preview" in result.html and "cm-collapsible" not in result.html
        assert 'data-keep-in-content="true"' in result.html
        assert "data-open-path" in result.html
        assert layout_items(["tool"], [block])[0].kind == "body"


@pytest.mark.parametrize("case", ["text", "failed", "missing", "invalid"])
def test_non_images_stay_inline(image_result, case):
    block, host, path = image_result
    if case == "text":
        block["result"] = "#File: 文本"
    elif case == "failed":
        block["success"] = False
    elif case == "missing":
        path.unlink()
    else:
        path.write_bytes(b"invalid")
    prepare_inline_image(block, host)
    result = render_block(block, RenderCtx(compact=True), True)
    assert result.home == "tool" and "tool-image-preview" not in result.html


def test_qt_preview_original(image_result, qtbot, monkeypatch):
    from app.widgets import card_viewers
    from app.widgets.markdown_block_viewer import ToolImageWidget, _image_block, parse_blocks

    block, host, _ = image_result
    prepare_inline_image(block, host)
    parsed = parse_blocks(content_to_markdown([block]))[0]
    assert parsed["tool_call_id"] == "call_img"
    widget = ToolImageWidget(_image_block(parsed, block["_inline_image"]))
    qtbot.addWidget(widget)
    widget.show()
    button = widget.findChild(QPushButton)
    assert button.iconSize().width() == 176
    assert button.iconSize().height() == 99
    actual = []
    monkeypatch.setattr(card_viewers, "_show_image_preview", lambda pix, parent: actual.append(pix.size()))
    qtbot.mouseClick(button, Qt.LeftButton)
    assert [(s.width(), s.height()) for s in actual] == [(640, 360)]
    snapshot = widget.grab().toImage()
    assert snapshot.pixelColor(button.geometry().center()).getRgb()[:3] == (255, 0, 0)



def test_servo_image_card(image_result, qtbot):
    from PyQt5.QtWidgets import QWidget
    from app.widgets.card_viewers import CodeWebViewer
    from app.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要 drifox-servo-host")
    block, host, path = image_result
    prepare_inline_image(block, host)
    owner = QWidget()
    qtbot.addWidget(owner)
    owner._content_data = [block]
    owner.resize(540, 300)
    chat = CodeWebViewer(owner)
    chat.resize(520, 280)
    owner.show()
    qtbot.waitUntil(lambda: chat._is_js_ready, timeout=15000)
    chat._markdown_text = content_to_markdown([block])
    chat._schedule_render(immediate=True)
    js = chat._run_js_sync
    query = "document.querySelector('#content-placeholder .tool-image-preview img')"
    qtbot.waitUntil(lambda: bool(js(f"!!({query})")), timeout=5000)
    qtbot.waitUntil(lambda: bool(js(f"{query}.naturalWidth && {query}.width === 176")))
    size = js(f"(() => {{ const i = {query}; return [i.naturalWidth,i.width,i.height,i.src] }})()")
    assert size[:3] == [640, 176, 99], size
    center = js(f"(() => {{ const r={query}.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2] }})()")
    frames = []
    chat.captureFrame(frames.append)
    qtbot.waitUntil(lambda: bool(frames))
    x, y = (round(v * chat.devicePixelRatioF()) for v in center)
    assert frames[0].pixelColor(x, y).getRgb()[:3] == (255, 0, 0)
    hits = []
    chat.previewImageRequested.connect(hits.append)
    js(f"{query}.parentElement.click()")
    qtbot.waitUntil(lambda: bool(hits))
    from PyQt5.QtCore import QUrl
    assert Path(QUrl(hits[0]).toLocalFile()) == path
