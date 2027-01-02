"""工作台差异能力：真实注册表、报告生成、跨会话拒绝与页复用。"""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from PyQt5 import sip
from PyQt5.QtCore import QObject
from plugins.qt_frontend.capabilities import ui_core
from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.widgets.diff_review_tab import DiffReviewTab


def test_diff_review_pool(qapp, monkeypatch):
    reg = CapabilityRegistry()
    ui_core.register(reg)
    owner, manager = QObject(), QObject()
    owner._current_session_id = "s"
    manager.workbench_panel = object()
    manager.get_current_window = lambda: owner
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: manager)
    cid = "ui.diff.review"
    pool = reg.build_pool(surface="ui", host=owner, plugin="sample", declared={cid})
    assert cid not in reg.build_pool(surface="ui", host=owner, plugin="other", declared=set())
    assert cid not in reg.build_pool(surface="tool", host=owner, plugin="sample", declared={cid})
    shown = []
    monkeypatch.setattr(DiffReviewTab, "open_report", lambda *args, **kw: shown.append((args, kw)))
    prepare = pool[cid]()
    patch = "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-old\n+new\n"
    with ThreadPoolExecutor(1) as jobs:
        present = jobs.submit(prepare, patch, title="差异", project_root="D:/repo", details="<img>\n&").result()
    assert present()
    args, kw = shown[0]
    assert args[:2] == (manager, owner) and args[3:] == ("差异", "D:/repo")
    assert kw == {"preview_slot": "sample"}
    assert "&lt;img&gt;" in args[2] and "a.txt" in args[2] and "diff-split" in args[2]
    owner._current_session_id = "another"
    assert not present() and len(shown) == 1
    owner._current_session_id = "s"
    with ThreadPoolExecutor(1) as jobs:
        assert not jobs.submit(present).result()
    reg.release_plugin("sample", surface="ui")
    assert not present() and len(shown) == 1


def test_preview_slot_isolation():
    class Tab(QObject):
        open_report = classmethod(DiffReviewTab.open_report.__func__)

        def __init__(self, host, owner, session_id, html, title, project_root):
            super().__init__()
            self.closed, self.title, self.html = False, title, html

        def load_report(self, html):
            self.html = html

        def mount(self, *, activate):
            assert activate

    owner = SimpleNamespace(_current_session_id="s")
    host = SimpleNamespace(is_workbench_visible=lambda: True)
    first = Tab.open_report(host, owner, "a", "A", "repo", preview_slot="p")
    assert first is Tab.open_report(host, owner, "b", "B", "repo", preview_slot="p")
    assert first.html == "b" and first.title == "B"
    assert first is not Tab.open_report(host, owner, "b", "B", "repo", preview_slot="q")
    assert first is not Tab.open_report(host, owner, "b", "B", "repo")
    for tab in tuple(owner._diff_review_tabs.values()):
        sip.delete(tab)
    assert not owner._diff_review_tabs
