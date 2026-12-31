"""助手汇报正文里引用真实文件，复用图片预览与本地视频打开链路。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import QPoint, Qt, QUrl
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.card_render_core import _render_markdown_to_html_cached_impl, _resolve_image_src
from plugins.qt_frontend.widgets.render.block_render import render_block
from plugins.qt_frontend.widgets.render.blocks import RenderCtx


@pytest.fixture
def media(tmp_path):
    picture = tmp_path / "效果 & 对比 #1 (新版).png"
    video = tmp_path / "演示 & 对比 #1 (新版).mp4"
    pixels = QImage(240, 120, QImage.Format_RGB32)
    pixels.fill(Qt.GlobalColor.red)
    assert pixels.save(str(picture))
    video.write_bytes((Path(__file__).parents[1] / "fixtures/webview-h264.mp4").read_bytes())
    return picture, video


def test_local_media_renderers(media):
    picture, video = media
    md = f"![效果]({picture.as_posix()})\n\n[观看演示]({video.as_posix()})\n\n![回放]({video.as_uri()})"
    block = {"type": "text", "text": md, "_output_phase": "final"}
    for html in (
        _resolve_image_src(_render_markdown_to_html_cached_impl(md)),
        render_block(block, RenderCtx(compact=True), True).html,
    ):
        assert f'src="{picture.as_uri()}"' in html
        assert html.count("<img ") == 1
        assert html.count(f'href="{video.as_uri()}"') == 2
        assert html.count('class="dfx-video-link"') == 2
        assert "观看演示" in html and "回放" in html


def test_verified_media_survive_history_and_gallery(media):
    from importlib import import_module

    from plugins.session_backend.core.conversation.message_content import normalize_message
    from plugins.qt_frontend.widgets.image_gallery import _images_from_text

    picture, video = media
    show = import_module("plugins.artifacts-manager.tools.show_artifacts")
    ui = import_module("plugins.artifacts-manager.ui")
    result = show._show_impl({}, paths=[str(picture), str(video)])
    original = {"role": "tool", "tool_call_id": "show", "content": result.content, "artifacts": result.artifacts}
    restored = normalize_message(original)
    assert restored is not None
    assert ui._load_history([restored], None) == result.artifacts
    html = render_block({"type": "text", "text": restored["content"]}, RenderCtx(), True).html
    assert picture.as_uri() in html and video.as_uri() in html
    text = restored["content"] + f"\n![回放]({video.as_uri()})"
    assert [item.path for item in _images_from_text(text, None)] == [str(picture)]


def test_gallery_only_collects_displayed_media(media):
    from plugins.qt_frontend.widgets.image_gallery import _images_from_text

    picture, video = media
    example = f"![示例]({picture.as_uri()})"
    text = f"`{example}`\n\n```md\n{example}\n```\n\n![结果]({picture.as_posix()})\n\n![回放]({video.as_posix()})"
    assert [item.path for item in _images_from_text(text, None)] == [str(picture)]


def test_reference_escapes_markdown_in_filename(tmp_path):
    from importlib import import_module

    show = import_module("plugins.artifacts-manager.tools.show_artifacts")
    picture = tmp_path / "对比 [[1]]() 图.png"
    picture.write_bytes(b"fixture")
    result = show._show_impl({}, paths=[str(picture)])
    html = render_block({"type": "text", "text": result.content}, RenderCtx(), True).html
    assert f'src="{picture.as_uri()}"' in html


def test_ignore_nonlocal_media_and_examples():
    md = (
        "[外链](https://example.org/a.mp4) [文档](/tmp/help.md) [网络](//example.org/file.mp4)\n\n"
        "`![代码](/tmp/demo.mp4)`\n\n```md\n![示范](/tmp/clip.mov)\n```"
    )
    html = render_block({"type": "text", "text": md}, RenderCtx(), True).html
    assert "dfx-video-link" not in html and "file:///" not in html
    assert "https://example.org/a.mp4" in html and "/tmp/help.md" in html


@pytest.mark.parametrize("streaming", [False, True])
def test_servo_visual_report(media, qtbot, streaming):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要 drifox-servo-host")
    picture, video = media
    md = f"![效果]({picture.as_posix()})\n\n[观看演示]({video.as_posix()})"
    owner = QWidget()
    qtbot.addWidget(owner)
    owner._content_data = [{"type": "text", "text": md, "_output_phase": "final"}]
    owner.resize(560, 370)
    chat = CodeWebViewer(owner)
    chat.resize(540, 350)
    owner.show()
    try:
        qtbot.waitUntil(lambda: chat._is_js_ready, timeout=15000)
        js = chat._run_js_sync
        if streaming:
            chat._streaming = True
            partial = md.split("](")[0] + "]("
            owner._content_data[0]["text"] = partial
            chat._append_markdown_chunk(partial)
            chat._schedule_render(immediate=True)
            qtbot.waitUntil(lambda: bool(js("document.querySelector('#content-placeholder')?.textContent")))
            owner._content_data[0]["text"] = md
            chat._append_markdown_chunk(md[len(partial) :])
            chat.finish_streaming()
        else:
            chat._streaming = False
            chat._markdown_text = md
            chat._schedule_render(immediate=True)
        qtbot.waitUntil(lambda: js("document.querySelector('#content-placeholder img')?.naturalWidth") == 240)
        assert js("document.querySelectorAll('#content-placeholder img').length") == 1
        assert js("document.querySelectorAll('a.dfx-video-link').length") == 1
        assert js("document.querySelector('a.dfx-video-link')?.textContent") == "观看演示"
        opened, previews = [], []
        chat.openFileRequested.connect(lambda path, call: opened.append((path, call)))
        chat.previewImageRequested.connect(previews.append)
        js("document.querySelector('a.dfx-video-link').click()")
        js("document.querySelector('#content-placeholder img').click()")
        qtbot.waitUntil(lambda: bool(previews))
        assert not opened
        assert Path(QUrl(previews[0]).toLocalFile()) == picture
        center = js("""(() => {
            const r = document.querySelector('a.dfx-video-link').getBoundingClientRect();
            return [r.x + r.width / 2, r.y + r.height / 2];
        })()""")
        qtbot.mouseClick(chat, Qt.MouseButton.LeftButton, pos=QPoint(*map(round, center)))
        qtbot.waitUntil(lambda: bool(opened))
        assert opened == [(str(video), "")]
    finally:
        chat.cleanup()
        owner.close()


def test_servo_relative_report_link_uses_owning_chat(qtbot, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from plugins.qt_frontend import links
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要 drifox-servo-host")
    opened = []
    monkeypatch.setattr(links, "caps_for", lambda *a, **k: lambda url: opened.append(QUrl(url)) or True)
    workdir = tmp_path / "临时 会话" / "win_1"
    workdir.mkdir(parents=True)
    report = workdir / "drifox-identity.html"
    report.touch()
    md = "[身份卡](drifox-identity.html?mode=1#card)"
    host = SimpleNamespace(_get_current_workdir=lambda: str(workdir))
    card = MessageCard(role="assistant", chat_host=host, animate_entry=False)
    qtbot.addWidget(card)
    card.resize(540, 200)
    card.set_content([{"type": "text", "text": md, "_output_phase": "final"}])
    card.ensure_rendered()
    card.show()
    try:
        qtbot.waitUntil(lambda: card.viewer is not None and card.viewer._is_js_ready, timeout=15000)
        chat = card.viewer
        js = chat._run_js_sync
        qtbot.waitUntil(lambda: bool(js("document.querySelector('#content-placeholder a')?.offsetWidth")))
        qtbot.waitUntil(card.is_layout_height_settled)
        # 等 Servo 提交链接所在帧后再点，脚本触发的 click 不应打开本地文件。
        with qtbot.waitSignal(chat.framePresented):
            js("document.querySelector('#content-placeholder a').style.background = '#eef6fa'")
        js("document.querySelector('#content-placeholder a').click()")
        center = js("""(() => {
            const r = document.querySelector('#content-placeholder a').getBoundingClientRect();
            return [r.x + r.width / 2, r.y + r.height / 2];
        })()""")
        qtbot.mouseClick(chat, Qt.MouseButton.LeftButton, pos=QPoint(*map(round, center)))
        qtbot.waitUntil(lambda: bool(opened))
        assert opened == [QUrl(report.as_uri() + "?mode=1#card")]
    finally:
        card.cleanup()
        card.close()
