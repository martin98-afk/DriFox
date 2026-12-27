"""真实 read → 卡片展示投影 → 网页及原生视图。"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QPushButton

from plugins.conversation_engine.core.conversation.message_content import content_to_markdown, ensure_content_blocks, make_tool_result_block
from plugins.qt_frontend.contracts.message_layout import layout_items
from plugins.tool_runtime.loaders.plugin_tool_loader import _PluginRegistryProxy
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from plugins.qt_frontend.widgets.render.block_render import render_block
from plugins.qt_frontend.widgets.render.blocks import RenderCtx
from plugins.qt_frontend.contracts.tool_result_view import prepare_result_view


@pytest.fixture
def image_result(tmp_path, qapp, monkeypatch):
    from drifox_zero.capabilities.registry import CapabilityRegistry
    import json

    manifest = Path(__file__).parents[2] / "plugins/system-core/.drifox-plugin/plugin.json"
    caps = json.loads(manifest.read_text("utf8"))["capabilities"]
    monkeypatch.setattr(CapabilityRegistry.get_instance(), "resolve_declared", lambda owner: frozenset(caps))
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
        prepare_result_view(block, host)
        assert content_to_markdown([block]) == original
        result = render_block(block, RenderCtx(compact=True, streaming=streaming, lazy_body=True), True)
        assert result.home == "tool"
        assert path.as_uri() in result.html
        assert "640 × 360" in result.html
        assert "tool-image-preview" in result.html and "cm-collapsible" not in result.html
        assert "data-keep-in-content" not in result.html
        assert "data-open-path" in result.html
        item = layout_items(["tool"], [block])[0]
        assert (item.kind, item.phase, item.name) == ("tool", "process", "read")
        assert render_block(block, RenderCtx(), True).home == "content"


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
    prepare_result_view(block, host)
    result = render_block(block, RenderCtx(compact=True), True)
    assert result.home == "tool" and "tool-image-preview" not in result.html


def test_qt_preview_original(image_result, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import card_viewers
    from plugins.qt_frontend.widgets.markdown_block_viewer import ToolResultWidget, _view_block, parse_blocks

    block, host, _ = image_result
    prepare_result_view(block, host)
    parsed = parse_blocks(content_to_markdown([block]))[0]
    assert parsed["tool_call_id"] == "call_img"
    from plugins.qt_frontend.widgets.markdown_block_viewer import ToolSectionWidget
    projected = _view_block(parsed, block["_result_view"])
    assert projected["type"] == "tool"
    widget = ToolSectionWidget._build(projected)
    assert isinstance(widget, ToolResultWidget)
    qtbot.addWidget(widget)
    widget.show()
    button = widget.findChild(QPushButton)
    assert button.iconSize().width() == 176
    assert button.iconSize().height() == 99
    actual = []
    monkeypatch.setattr(card_viewers, "_show_image_preview", lambda pix, parent, **kw: actual.append(pix.size()))
    qtbot.mouseClick(button, Qt.LeftButton)
    assert [(s.width(), s.height()) for s in actual] == [(640, 360)]
    snapshot = widget.grab().toImage()
    assert snapshot.pixelColor(button.geometry().center()).getRgb()[:3] == (255, 0, 0)



@pytest.mark.parametrize("grouped", [False, True])
def test_servo_image_card(image_result, qtbot, grouped, request):
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要 drifox-servo-host")
    block, host, path = image_result
    prepare_result_view(block, host)
    owner = QWidget()
    qtbot.addWidget(owner)
    owner._content_data = [block]
    if grouped:
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        registry = UIPluginRegistry()
        plugin = "system-message-output"
        assert registry.load_plugin(plugin, Path(__file__).parents[2] / "plugins" / plugin)
        request.addfinalizer(lambda: registry.unload_plugin(plugin))
        owner._output_mode = registry.get_ui_module("message_output:focus-summary")
        owner._content_data.append({"type": "text", "text": "最后总结", "_output_phase": "final"})
    owner.resize(540, 300)
    chat = CodeWebViewer(owner)
    chat.resize(520, 280)
    owner.show()
    qtbot.waitUntil(lambda: chat._is_js_ready, timeout=15000)
    chat._streaming = False
    assert chat._tool_compact_mode == grouped
    chat._markdown_text = content_to_markdown(owner._content_data)
    chat._schedule_render(immediate=True)
    js = chat._run_js_sync
    query = "document.querySelector('#content-placeholder .tool-image-preview img')"
    qtbot.waitUntil(lambda: bool(js(f"!!({query})")), timeout=5000)
    if grouped:
        assert js(f"!!{query}.closest('.dfx-group-body[data-group-hidden]')")
        assert js("document.querySelectorAll('.dfx-group-button').length") == 1
        js("document.querySelector('.dfx-group-button').click()")
        qtbot.waitUntil(lambda: bool(js(f"{query}.closest('.dfx-group-body').clientHeight > 130")))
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
    chat.cleanup()
    owner.close()


def test_read_preview_below_fold_and_rewritten_path(image_result, qtbot):
    """离屏长回复和同一路径覆盖后，读取新一代图片并保留原图入口。"""
    import json
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from plugins.qt_frontend.widgets.render_helpers import _result_items_html
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要 drifox-servo-host")
    block, host, path = image_result
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(540, 300)
    chat = CodeWebViewer(owner)
    chat.resize(520, 280)
    owner.show()
    js = chat._run_js_sync
    try:
        qtbot.waitUntil(lambda: chat._is_js_ready, timeout=15000)
        for width, color in [(640, Qt.red), (320, Qt.blue)]:
            if width == 320:
                image = QImage(width, 180, QImage.Format_RGB32)
                image.fill(color)
                assert image.save(str(path))
            prepare_result_view(block, host)
            html = _result_items_html(block["_result_view"])
            js("""
                document.getElementById('content-placeholder').innerHTML =
                    '<div style="height:6000px"></div>' + %s;
                window.thumb = document.querySelector('.tool-image-preview img');
            """ % json.dumps(html))
            qtbot.waitUntil(lambda: js("window.thumb.complete") is True, timeout=3000)
            assert js("window.thumb.naturalWidth") == width
            js("window.thumb.closest('.tool-result-view').previousElementSibling.remove()")
            qtbot.waitUntil(lambda: js("window.thumb.width") == 176)
            assert js("window.thumb.height") == 99
            center = js("""(() => {
                const r = window.thumb.getBoundingClientRect();
                return [r.x + r.width / 2, r.y + r.height / 2];
            })()""")
            x, y = (round(v * chat.devicePixelRatioF()) for v in center)
            frames = []
            chat.captureFrame(frames.append)
            qtbot.waitUntil(lambda: bool(frames))
            assert frames[0].pixelColor(x, y).getRgb()[:3] == (
                (255, 0, 0) if color == Qt.red else (0, 0, 255)
            )
    finally:
        chat.cleanup()
        owner.close()


def test_focus_result_and_history(image_result, qtbot):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.message_card import MessageCard

    block, host, _ = image_result
    registry = UIPluginRegistry()
    plugin = "system-message-output"
    assert registry.load_plugin(plugin, Path(__file__).parents[2] / "plugins" / plugin)
    try:
        focus = registry.get_ui_module("message_output:focus-summary")
        for replay in (False, True):
            card = MessageCard(role="assistant")
            qtbot.addWidget(card)
            card._parent = host
            card._output_mode = focus
            if replay:
                card.set_content([block])
            else:
                card.append_tool_result("read", block["arguments"], block["result"], True, tool_call_id="call_img")
            assert card._content_data[0]["_result_view"]
            blocks = [*card._content_data, {"type": "text", "text": "总结", "_output_phase": "final"}]
            items = layout_items(("body", "body"), blocks)
            assert focus.layout(tuple(x.kind for x in items), items=items, streaming=False) == ((0, 1, False),)
            from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer, ToolResultWidget

            viewer = MarkdownBlockViewer()
            qtbot.addWidget(viewer)
            viewer._output_mode = focus
            viewer._streaming = False
            group = viewer._build_block_widget(viewer._planned_items(blocks)[0][1])
            qtbot.addWidget(group)
            assert not group.opened
            group.header.click()
            assert group.opened and isinstance(group._widgets[0], ToolResultWidget)
            assert group._widgets[0].findChild(QPushButton).iconSize().width() == 176
            group.header.click()
            card.cleanup()
    finally:
        registry.unload_plugin(plugin)


def test_plugin_change_only_reprojects_affected_tool(qtbot, monkeypatch):
    from PyQt5.QtCore import QObject, pyqtSignal
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.markdown_block_viewer import ToolResultWidget, _view_block, parse_blocks
    from PyQt5.QtWidgets import QLabel

    class Host(QObject):
        _tool_registry_changed = pyqtSignal(int)

    host = Host()
    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    card._parent = host
    registry = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "get_instance", lambda: registry)
    calls = []

    def install(value):
        def view(ctx):
            calls.append(value)
            ctx["arguments"]["name"] = "已改"
            return {"version": 1, "header": False, "items": [{"kind": "text", "text": value}]}

        registry.register("demo_view", {}, source="plugin:demo", danger="safe", result_view=view)
        host._tool_registry_changed.emit(registry.version)

    install("一")
    card.append_tool_result("demo_view", {"name": "原值"}, "原文", True, tool_call_id="demo")
    block = card._content_data[0]
    assert block["arguments"]["name"] == "原值"
    registry.register("other", {}, source="plugin:other", danger="safe")
    host._tool_registry_changed.emit(registry.version)
    qtbot.wait(15)
    assert calls == ["一"]
    install("<b>二</b>")
    qtbot.waitUntil(lambda: len(calls) == 2)
    assert "&lt;b&gt;二&lt;/b&gt;" in render_block(block, RenderCtx(), True).html
    parsed = parse_blocks(content_to_markdown([block]))[0]
    native = ToolResultWidget(_view_block(parsed, block["_result_view"]))
    qtbot.addWidget(native)
    assert native.findChild(QLabel).textFormat() == Qt.PlainText
    registry.unregister("demo_view")
    host._tool_registry_changed.emit(registry.version)
    qtbot.waitUntil(lambda: "_result_view" not in block)
    assert "_view_key" not in block and block["result"] == "原文"
    assert "tool-result-view" not in render_block(block, RenderCtx(), True).html
    card.cleanup()


def test_invalid_view_and_missing_capability_fall_back(image_result, monkeypatch):
    from drifox_zero.capabilities.registry import CapabilityRegistry

    block, host, _ = image_result
    prepare_result_view(block, host)
    assert "_result_view" in block
    monkeypatch.setattr(CapabilityRegistry.get_instance(), "resolve_declared", lambda _: frozenset())
    prepare_result_view(block, host)
    assert "_result_view" not in block
    entry = ToolRegistry.get_instance().get("read")
    for data in [{"version": 2}, {"version": 1, "items": [{"kind": "html"}]},
                 {"version": 1, "items": [{"kind": "image", "arg": "path", "width": 50,
                                             "height": 50, "action": "preview_image"}]}]:
        monkeypatch.setattr(entry, "result_view", lambda _, value=data: value)
        prepare_result_view(block, host)
        assert "_result_view" not in block
