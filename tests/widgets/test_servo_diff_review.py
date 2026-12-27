"""通过 Servo 中的审阅按钮验证路径、复制和评论的宿主回调。"""

import json
from pathlib import Path

import pytest
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QApplication, QTextEdit, QWidget

from plugins.qt_frontend.utils.diff_html import DiffHtmlGenerator, ToolPayloadHtmlGenerator
from plugins.qt_frontend.utils.diff_viewer import DiffViewerWindow
from plugins.qt_frontend.utils.input_context import read_context
from plugins.qt_frontend.widgets.cards.settings.diff_viewer_card import DiffViewerCard
from plugins.qt_frontend.widgets.diff_review_bridge import ReviewBridge
from plugins.qt_frontend.widgets.diff_review_tab import DiffReviewView
from plugins.qt_frontend.widgets.servo_view import servo_host_path


class ContextInput(QTextEdit):
    files_dropped = pyqtSignal(list)


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_review_actions_in_servo(qtbot, tmp_path, monkeypatch):
    host = QWidget()
    qtbot.addWidget(host)
    owner = QWidget(host)
    owner.input_area = ContextInput(owner)
    added = []
    owner.input_area.files_dropped.connect(added.extend)
    owner._current_session_id = "chat"
    host.get_current_window = lambda: owner
    view = DiffReviewView(owner, tmp_path, lambda parent: ReviewBridge(host, owner, "chat", parent))
    view.resize(420, 280)
    view.show()
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    source = tmp_path / "a.py"
    source.touch()
    html = DiffHtmlGenerator.generate_html_report(
        "--- a/a.py\n+++ b/a.py\n@@ -1,3 +1,3 @@\n-old\n+new\n context\n-last\n+next\n"
    )
    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        view.load_report(html)

    def evaluate(script):
        result = []
        view.runJavaScript(script, result.append)
        qtbot.waitUntil(lambda: bool(result), timeout=5000)
        return result[0]

    qtbot.waitUntil(lambda: evaluate("!!document.querySelector('.line-action')"), timeout=10000)
    for layout in ("unified", "split", "unified"):
        evaluate(f"document.getElementById('btn-{layout}').click()")
        assert evaluate("document.querySelector('.change-nav output').textContent") == "2"
    evaluate("document.querySelector('.change-nav .next').click(); document.getElementById('btn-split').click()")
    assert evaluate("document.querySelector('.change-nav output').textContent") == "1/2"
    evaluate("document.querySelector('.change-nav .next').click()")
    assert evaluate("document.querySelector('.change-nav output').textContent") == "2/2"
    evaluate("""document.querySelector('.open-source').click();
        document.querySelector('.copy-path').click();
        document.querySelector('.diff-split .ds-pair .ds-side:last-child .line-action').click();
        document.getElementById('btn-unified').click();
        const note=document.querySelector('textarea'); note.value='补充边界检查';
        note.dispatchEvent(new Event('input')); document.querySelector('[type=submit]').click()""")
    qtbot.waitUntil(lambda: len(added) == 1)
    assert owner.input_area.toPlainText() == ""
    content = read_context(added[0]) or ""
    assert "新版第 1 行" in content
    assert "> new\n补充边界检查" in content
    assert opened and source.samefile(opened[0])
    assert QApplication.clipboard().text() == "a.py"


@pytest.mark.parametrize("lazy", [True, False], ids=["lazy", "preloaded"])
@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_review_switches_files_in_one_layout(qtbot, tmp_path, lazy):
    host = QWidget()
    qtbot.addWidget(host)
    view = DiffReviewView(host, tmp_path, lambda parent: ReviewBridge(host, host, "chat", parent))
    view.resize(720, 360)
    view.show()
    report = DiffHtmlGenerator.generate_html_report(
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-x\n+y\n"
        "--- a/lib/b.py\n+++ b/lib/b.py\n@@ -9 +15 @@\n-before\n+print('</script>&')\n",
        default_view="split",
        lazy_load=lazy,
        light=False,
    )

    def evaluate(script):
        results = []
        view.runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        view.load_report(report)
    qtbot.waitUntil(lambda: evaluate("!!document.querySelector('.line-action')"), timeout=10000)
    assert evaluate("document.querySelector('#file-0 .diff-split').offsetHeight > 0")
    assert evaluate("document.querySelector('#file-1').offsetHeight") == 0
    evaluate("document.querySelector('.path-picker').click()")
    assert evaluate("document.querySelector('.file-menu').offsetHeight > 0")
    evaluate("document.querySelector('[data-target=file-1]').click()")
    assert evaluate("document.querySelector('.path-file').textContent") == "b.py"
    assert evaluate("document.querySelector('#file-0').offsetHeight") == 0
    assert evaluate("document.querySelector('#file-1 .diff-split').offsetHeight > 0")
    code = evaluate("document.querySelector('#file-1 .ds-side:last-child .ds-code').textContent")
    assert code == "print('</script>&')"
    evaluate("""document.querySelector('#file-1 .ds-side:last-child .line-action').click();
        document.querySelector('textarea').value = '保留草稿';
        document.querySelector('#btn-unified').click();
        document.querySelector('[data-target=file-0]').click()""")
    assert evaluate("document.querySelector('#file-0 .diff-unified').offsetHeight > 0")
    assert evaluate("document.querySelector('#file-1').offsetHeight") == 0
    evaluate("document.querySelector('[data-target=file-1]').click()")
    assert evaluate("document.querySelector('#file-1 .diff-unified textarea').value") == "保留草稿"
    assert evaluate("document.querySelector('.review-note strong').textContent") == "新版第 15 行"
    assert evaluate("document.querySelectorAll('.review-note').length") == 1

    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        view.load_report(DiffHtmlGenerator.generate_html_report(""))
    assert evaluate("document.querySelector('.empty-state').offsetHeight > 0")
    assert evaluate("document.querySelectorAll('.view-bar').length") == 0


@pytest.mark.parametrize("window", [False, True], ids=["card", "dialog"])
@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_preview_link_copy_and_document_cleanup(qtbot, tmp_path, monkeypatch, window):
    monkeypatch.chdir(tmp_path)
    preview = DiffViewerWindow() if window else DiffViewerCard()
    qtbot.addWidget(preview.widget if window else preview)
    view = preview._webview
    preview.show()

    def evaluate(script):
        results = []
        view.runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    name = "a%20+b.py"
    target = tmp_path / name
    target.touch()
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(Path(url.toLocalFile())))
    report = DiffHtmlGenerator.generate_html_report(f"--- a/{name}\n+++ b/{name}\n@@ -1 +1 @@\n-old\n+new")
    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        preview.load_html(report)
    first = Path(view.url().toLocalFile())

    def click_file():
        evaluate("document.querySelector('.open-source').click()")
        return bool(opened)

    qtbot.waitUntil(click_file, timeout=5000)
    assert opened[0] == target
    args = {"内容": "<script>plain text only</script>" + "图表" * 60000, "count": 3}
    report = ToolPayloadHtmlGenerator.generate_html_report("write", "abc", args, light=True)
    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        preview.load_html(report)
    qtbot.waitUntil(lambda: not first.exists())
    second = Path(view.url().toLocalFile())

    def click_copy():
        evaluate("document.querySelector('.cbtn').click()")
        return QApplication.clipboard().text().startswith("{")

    QApplication.clipboard().clear()
    qtbot.waitUntil(click_copy, timeout=5000)
    assert json.loads(QApplication.clipboard().text()) == args
    if window:
        preview.close()
        qtbot.waitUntil(lambda: preview.widget is None)
        assert preview not in DiffViewerWindow._instances
    else:
        preview.clear()
    qtbot.waitUntil(lambda: not second.exists(), timeout=5000)
