from pathlib import Path

from PyQt5.QtCore import QUrl
from PyQt5.QtGui import QImage, QPixmap

from plugins.qt_frontend.contracts.tool_result_view import Image, ResultView
from plugins.qt_frontend.widgets.image_gallery import build_session_gallery, collect_session_preview_images


def _png(path, color, size=(20, 14)):
    image = QImage(size[0], size[1], QImage.Format_RGB32)
    image.fill(color)
    assert image.save(str(path))
    return str(path)


class _FakeHost:
    def __init__(self, batches, cards, workdir):
        self._message_batch = batches
        self._batch_cards = cards
        self.chat_layout = None
        self._workdir = str(workdir)

    def _get_current_workdir(self):
        return self._workdir


class _FakeCard:
    def __init__(self, role, content_data=None, sources=None):
        self.role = role
        self._content_data = content_data
        self._preview_image_sources = sources or []

    def get_inline_panel(self, panel_id):
        return None


def test_collect_session_images_from_unrendered_batches(tmp_path):
    a = _png(tmp_path / "a.png", 0xFF0000)
    b = _png(tmp_path / "b.png", 0x00FF00)
    c = _png(tmp_path / "c.png", 0x0000FF)
    batches = [
        [{"role": "user", "content": "hi", "_image_attachments": [a]}],
        [{"role": "assistant", "content": f"见图 ![x]({QUrl.fromLocalFile(b).toString()})"}],
        [{
            "role": "tool",
            "name": "show_artifacts",
            "content": "ok",
            "artifacts": [
                {"path": c, "kind": "image"},
                {"path": str(tmp_path / "note.txt"), "kind": "text"},
                {"path": a, "kind": "image"},
            ],
        }],
    ]
    host = _FakeHost(batches, [None, None, None], tmp_path)
    images = collect_session_preview_images(host)
    assert [Path(img.path).name for img in images] == ["a.png", "b.png", "c.png"]


def test_collect_mixed_markup_skips_code_and_does_not_cache_deleted_paths(tmp_path):
    html = _png(tmp_path / "figure.png", 0x123456)
    other = _png(tmp_path / "second.png", 0xABCDEF)
    ignored = _png(tmp_path / "code.png", 0x445566)
    body = (
        "普通中文回复没有插图。" * 1000
        + f'\n<IMG ALT="图" SRC="{html}">\n'
        + f"\n`![示例]({ignored})`\n![正文](<{other}>)\n"
        + f'\n~~~html\n<img src="{ignored}">\n~~~\n'
    )
    host = _FakeHost([[{"role": "assistant", "content": body}]], [], tmp_path)
    assert [img.path for img in collect_session_preview_images(host)] == [other, html]
    Path(other).unlink()
    assert [img.path for img in collect_session_preview_images(host)] == [html]


def test_collect_read_image_from_rendered_card(tmp_path):
    target = _png(tmp_path / "shot.png", 0x123456)
    view = ResultView(True, (Image(target, 176, 120, 1),))
    card = _FakeCard(
        "assistant",
        content_data=[
            {"type": "text", "text": "已读取"},
            {"type": "tool_result", "name": "read", "result": "[图片: shot.png]", "_result_view": view},
        ],
    )
    host = _FakeHost([[{"role": "assistant", "content": ""}]], [[card]], tmp_path)
    images = collect_session_preview_images(host)
    assert [img.path for img in images] == [target]


def test_collect_user_card_sources_and_dedup(tmp_path):
    a = _png(tmp_path / "a.png", 0xFF0000)
    card = _FakeCard("user", sources=[(a, None, a)])
    host = _FakeHost(
        [
            [{"role": "user", "content": "hi", "_image_attachments": [a]}],
            [{
                "role": "tool",
                "name": "show_artifacts",
                "content": "ok",
                "artifacts": [{"path": a, "kind": "image"}],
            }],
        ],
        [[card], None],
        tmp_path,
    )
    images = collect_session_preview_images(host)
    assert [img.path for img in images] == [a]


def test_build_session_gallery_locates_current_and_inserts_unknown(tmp_path, qapp):
    a = _png(tmp_path / "a.png", 0xFF0000)
    b = _png(tmp_path / "b.png", 0x00FF00)
    host = _FakeHost(
        [
            [{"role": "user", "content": "hi", "_image_attachments": [a]}],
            [{"role": "user", "content": "hi", "_image_attachments": [b]}],
        ],
        [None, None],
        tmp_path,
    )
    items, index = build_session_gallery(host, QPixmap(a), b)
    assert [img.path for img in items] == [a, b]
    assert index == 1

    remote = "https://example.com/remote.png"
    pixmap = QPixmap(a)
    items, index = build_session_gallery(host, pixmap, remote)
    assert index == 0 and items[0].key == "url:" + remote
    assert len(items) == 3

    items, index = build_session_gallery(host, QPixmap(a), a)
    assert index == 0 and len(items) == 2


def test_collect_read_image_from_unrendered_tool_message(tmp_path):
    shot = _png(tmp_path / "shot.png", 0x336699)
    host = _FakeHost(
        [
            [{"role": "assistant", "content": ""}],
            [{
                "role": "tool",
                "name": "read",
                "arguments": {"path": "shot.png"},
                "content": "[图片: shot.png (1.0 KB, .PNG)]",
                "success": True,
            }],
        ],
        [None, None],
        tmp_path,
    )
    images = collect_session_preview_images(host)
    assert [img.path for img in images] == [shot]


def test_show_image_preview_passes_session_gallery(tmp_path, qapp, monkeypatch):
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets import card_viewers
    from plugins.qt_frontend.widgets import image_lightbox

    a = _png(tmp_path / "a.png", 0xFF0000)
    b = _png(tmp_path / "b.png", 0x00FF00)
    host = QWidget()
    host._message_batch = [
        [{"role": "user", "content": "hi", "_image_attachments": [a]}],
        [{"role": "user", "content": "hi", "_image_attachments": [b]}],
    ]
    host._batch_cards = [None, None]
    host._get_current_workdir = lambda: str(tmp_path)
    captured = {}

    class _FakeLightbox:
        def __init__(self, pixmap, parent=None, **kwargs):
            captured.update(kwargs)
            self.annotations = None

        def exec_(self):
            return 0

        def deleteLater(self):
            pass

    monkeypatch.setattr(image_lightbox, "ImageLightbox", _FakeLightbox)
    card_viewers._show_image_preview(QPixmap(b), parent=host, gallery_source=b)
    assert [image.path for image in captured["gallery"]] == [a, b]
    assert captured["index"] == 1


def test_session_host_resolves_tab_manager_shell(tmp_path, qapp):
    a = _png(tmp_path / "a.png", 0xFF0000)
    b = _png(tmp_path / "b.png", 0x00FF00)
    host = _FakeHost(
        [
            [{"role": "user", "content": "hi", "_image_attachments": [a]}],
            [{"role": "user", "content": "hi", "_image_attachments": [b]}],
        ],
        [None, None],
        tmp_path,
    )

    class _Shell:
        def window(self):
            return self

        def parent(self):
            return None

        def get_current_window(self):
            return host

    shell = _Shell()
    items, index = build_session_gallery(shell, QPixmap(b), b)
    assert [image.path for image in items] == [a, b]
    assert index == 1
