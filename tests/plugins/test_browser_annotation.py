# -*- coding: utf-8 -*-
"""浏览器页面批注：批注脚本注入面、事件处理与引用文本组装。"""
import importlib.util
import sys
import types
from pathlib import Path

from PyQt5.QtCore import QObject

_UI_DIR = Path(__file__).resolve().parents[2] / "plugins" / "system-browser" / "ui"


def _load_ui():
    name = "browser_annot_ui"
    if name not in sys.modules:
        pkg = types.ModuleType(name)
        pkg.__path__ = [str(_UI_DIR)]
        sys.modules[name] = pkg
    for mod_name in ("design_mode_core", "design_mode"):
        full = f"{name}.{mod_name}"
        if full not in sys.modules:
            spec = importlib.util.spec_from_file_location(full, _UI_DIR / f"{mod_name}.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[full] = mod
            spec.loader.exec_module(mod)
    return sys.modules[f"{name}.design_mode_core"], sys.modules[f"{name}.design_mode"]


class _Card(QObject):
    def __init__(self):
        super().__init__()
        self.attached = []
        self.status = []

    def _current_view(self):
        return None

    def current_url(self):
        return "https://fallback.example/"

    def attach_context(self, title, text, note=""):
        self.attached.append((title, text, note))
        return True

    def _set_status(self, text):
        self.status.append(text)

    def _changed(self):
        pass


def test_annotation_js_and_prompt_contract(qapp):
    core, _mode = _load_ui()
    js = core.js_annotation_install()
    assert "window.__drifoxAnnot" in js
    assert "drifox-annot-toolbar" in js and "drifox-annot-badge" in js
    assert "sendAll" in js and "setProperty" in js
    assert "drifox-annot-config-toggle" in js and "drifox-annot-point" in js
    assert "hasAnnotationContent" in js and "drifox-annot-cursor-style" in js
    assert "drifox-annot-swatch" in js and "drifox-annot-style-input" in js
    assert "window.__drifoxAnnot" in core.js_annotation_poll()
    assert "stop()" in core.js_annotation_stop()

    text = core.build_annotations_prompt(
        url="https://example.com/page",
        title="示例页",
        items=[
            {
                "index": 1,
                "kind": "element",
                "selector": "button#run",
                "text": "测试按钮",
                "comment": "改大一点",
                "html": "<button id='run'>测试按钮</button>",
                "styles": {"color": "red"},
                "changes": {"text": "新按钮", "color": "rgb(255, 0, 0)"},
                "rect": {"x": 10, "y": 20, "w": 120, "h": 50},
            },
            {
                "index": 2,
                "kind": "point",
                "comment": "这里留白太多",
                "clientX": 33,
                "clientY": 44,
            },
        ],
    )
    assert "页面批注（2 处）" in text
    assert "页面：https://example.com/page" in text
    assert "备注：改大一点" in text
    assert "元素：button#run" in text
    assert "文本：测试按钮" in text
    assert "```html" in text and "```css" in text
    assert "color: red" in text
    assert "修改项：" in text
    assert "- 文本：新按钮" in text
    assert "- 文本颜色：rgb(255, 0, 0)" in text
    assert "## 批注 2（位置）" in text
    assert "位置：x=33 y=44" in text


def test_annotation_send_event_attaches_context(qapp):
    _core, mode_mod = _load_ui()
    card = _Card()
    dm = mode_mod.DesignMode(card)
    dm._active = True
    dm._note = "总备注"
    dm._handle_event(
        {
            "type": "send",
            "url": "https://example.com/edit",
            "title": "编辑页",
            "items": [
                {
                    "index": 1,
                    "kind": "element",
                    "selector": "input#title",
                    "text": "",
                    "comment": "",
                    "html": "<input id='title'>",
                    "styles": {},
                    "rect": {"x": 1, "y": 2, "w": 30, "h": 40},
                }
            ],
        }
    )
    assert dm.is_active() is False
    assert len(card.attached) == 1
    title, text, note = card.attached[0]
    assert title == "页面批注 · 1 处"
    assert note == "总备注"
    assert "元素：input#title" in text
    assert "页面：https://example.com/edit" in text
    assert any("批注" in s for s in card.status)


def test_annotation_close_event_stops_mode(qapp):
    _core, mode_mod = _load_ui()
    card = _Card()
    dm = mode_mod.DesignMode(card)
    dm._active = True
    dm._handle_event({"type": "close"})
    assert dm.is_active() is False
    assert card.attached == []
    assert any("退出批注" in s for s in card.status)
