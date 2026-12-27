"""在临时草稿和离屏 Servo 中验证随包 WebView 列表，避免依赖现有业务插件。"""

import importlib
import json
import runpy
import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import QObject

from plugins.qt_frontend.widgets.servo_view import servo_host_path

SKILLS = Path(__file__).resolve().parents[2] / "plugins/system-skills/skills"


@pytest.fixture
def draft(tmp_path, monkeypatch):
    make = runpy.run_path(str(SKILLS / "plugin-creator/scripts/workspace.py"))["workspace"]
    base = tmp_path.resolve()
    name = "sample-list"
    make(base, "create", name, ["ui"], "任务", ui="web-list")
    make(base, "check", name)
    monkeypatch.syspath_prepend(str(base / "plugin-drafts"))
    try:
        yield importlib.import_module(name + ".ui.page")
    finally:
        for module in list(sys.modules):
            if module == name or module.startswith(name + "."):
                sys.modules.pop(module, None)


def test_coalesced_rows(draft, qapp):
    class Page(QObject):
        view = True

        def run_js(self, script):
            self.batch = dict(json.loads(script.split("window.__drifoxEvents(")[-1][:-1]))

        def on_ready(self):
            pass

    page = Page()
    bridge = importlib.import_module(draft.__package__ + ".webui.bridge").WebUIBridge(page)
    bridge.ready()
    bridge.emit("title", "first")
    bridge.emit_rows("edits", base=4, rev=5, rows={"a": 1})
    bridge.emit_rows("edits", base=5, rev=6, rows={"b": 2})
    bridge.emit_rows("edits", base=6, rev=7, rows={"a": 3})
    bridge.emit("title", "last")
    bridge._flush_events()
    assert page.batch == {"title": "last", "edits": {"base": 4, "rev": 7, "rows": {"a": 3, "b": 2}}}
    # 有缺口时保留新基线，前端才能发现版本跳跃。
    bridge.emit_rows("edits", base=7, rev=8, rows={"a": 0})
    bridge.emit_rows("edits", base=10, rev=11, rows={"b": 5})
    bridge._flush_events()
    assert page.batch["edits"] == {"base": 10, "rev": 11, "rows": {"b": 5}}


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_scaffold_scroll_and_recover(draft, qtbot):
    class Probe(draft.PluginPage):
        snapshots = 0

        def rpc_snapshot(self):
            self.snapshots += 1
            return super().rpc_snapshot()

    # 与实际插件保持同一资源目录。
    Probe.__module__ = draft.__name__
    page = Probe()
    qtbot.addWidget(page)
    page.resize(310, 440)
    page.show()

    def js(source):
        results = []
        page.view.page().runJavaScript(source, results.append)
        qtbot.waitUntil(lambda: bool(results))
        return results[0]

    def ready():
        qtbot.waitUntil(lambda: page._ready and js("!!document.querySelector('.list-item button')"), timeout=10000)

    ready()
    assert js("list.isVirtual() && document.querySelectorAll('.list-item').length < 40")
    assert js("!list.patch(-1, {}) && !list.patch(0, {id:'other'}) && list.items[0].id === '0'")
    js("window.before = new Set(document.querySelectorAll('.list-item')); list.scrollToIndex(321)")
    selector = """.list-item[data-key="321"]"""
    qtbot.waitUntil(lambda: js(f"!!document.querySelector('{selector}')"))
    assert js("Array.from(document.querySelectorAll('.list-item')).some(n => before.has(n))")
    js(f"document.querySelector('{selector} button').click()")
    qtbot.waitUntil(lambda: js("list.items[321].done && !list.items[0].done"))
    assert js(f"document.querySelector('{selector} button').getAttribute('aria-pressed')") == "true"
    page.rpc_toggle("0")
    page.rpc_toggle("1")
    page.rpc_toggle("0")
    qtbot.waitUntil(lambda: js("list.items[1].done && !list.items[0].done && rev === 4"))
    assert page.snapshots == 1
    # 过期和跳号都不能回写旧数据。缺口仅触发一次恢复。
    js("""window.__drifoxEvents([['edits', {base:0, rev:1, rows:{'1':{id:'1', done:false}}}]])""")
    assert js("rev === 4 && list.items[1].done")
    js("""rev = 1; window.__drifoxEvents([
        ['edits', {base:2, rev:3, rows:{}}],
        ['edits', {base:3, rev:4, rows:{}}]
    ])""")
    qtbot.waitUntil(lambda: page.snapshots == 2 and js("list.items[1].done && rev === 4"))
    js("list.scrollToIndex(0)")
    qtbot.waitUntil(
        lambda: js("""document.querySelector('[data-key="1"] button')?.getAttribute('aria-pressed') === 'true'""")
    )
    page.hide()
    page._suspend_view()
    page.rpc_toggle("2")
    page.show()
    ready()
    assert js("list.items[1].done && list.items[2].done && list.items[321].done && rev === 5")
    assert page.snapshots == 3
