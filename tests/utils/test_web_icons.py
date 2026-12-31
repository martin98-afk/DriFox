"""校验纯 HTML 和原生控件实际使用同一份 Lucide 资源。"""

import base64
from pathlib import Path
from xml.etree import ElementTree

from PyQt5.QtCore import QFile, QIODevice

from plugins.qt_frontend.utils import icons_light_rc, icons_rc  # noqa: F401
from plugins.qt_frontend.utils.web_icon_data import WEB_ICON_SVG
from plugins.qt_frontend.utils.web_icons import icon_css, icon_url
from generate_icon_qrc import WEB_ICONS


def test_web_and_native_icon_assets_match():
    assert WEB_ICON_SVG.keys() == WEB_ICONS.keys()
    for name, stem in WEB_ICONS.items():
        for prefix, color in (("icons", "#ffffff"), ("icons_light", "#333333")):
            resource = QFile(f":/{prefix}/{stem}.svg")
            assert resource.open(QIODevice.ReadOnly), resource.fileName()
            svg = bytes(resource.readAll()).strip().replace(b"\r\n", b"\n")
            encoded = icon_url(name, color).partition("base64,")[2].split('"')[0]
            assert base64.b64decode(encoded) == svg, resource.fileName()


def test_icon_css_deduplicates_resources_and_respects_theme():
    styles = ".first{background:var(--df-icon-file)}.other{background:var(--df-icon-file)}"
    for light in (True, False):
        css = icon_css(styles, light=light)
        assert css.count("data:image/svg+xml") == 1
        assert icon_url("file", "#333333" if light else "#ffffff") in css
    css = icon_css(styles)
    assert css.count("data:image/svg+xml") == 2
    assert ":root[data-scheme=dark]" in css


def test_qt_archives_match_every_source_file():
    root = Path(__file__).resolve().parents[2]
    for name, manifest in (("icons", "icons/icons.qrc"), ("icons_light", "icons/light/icons_light.qrc")):
        path = root / manifest
        for item in ElementTree.parse(path).iter("file"):
            file = QFile(f":/{name}/{item.text}")
            assert file.open(QIODevice.ReadOnly), file.fileName()
            expected = (path.parent / item.text).read_bytes()
            actual = bytes(file.readAll())
            if item.text.endswith((".svg", ".txt")):
                actual = actual.replace(b"\r\n", b"\n")
                expected = expected.replace(b"\r\n", b"\n")
            assert actual == expected, item.text


def test_resource_compiler_writes_a_loadable_archive(tmp_path):
    from PyQt5.QtCore import QResource
    from tools.compile_qrc import compile_qrc
    from tools.eol_guard import write_text_keep_eol

    file = tmp_path / "icon.svg"
    write_text_keep_eol(file, "<svg/>")
    source = tmp_path / "test.qrc"
    write_text_keep_eol(source, '<RCC><qresource prefix="/isolated"><file>icon.svg</file></qresource></RCC>')
    dest = tmp_path / "test.rcc"
    assert compile_qrc(str(source), str(dest)) == 0
    assert QResource.registerResource(str(dest))
    try:
        resource = QFile(":/isolated/icon.svg")
        assert resource.open(QIODevice.ReadOnly)
        assert bytes(resource.readAll()) == file.read_bytes()
        resource.close()
        del resource
    finally:
        assert QResource.unregisterResource(str(dest))
