"""在离屏 Servo 中验证大差异阅读、评论、审阅进度和回合局部还原。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import QPoint, Qt, pyqtSignal
from PyQt5.QtWidgets import QTextEdit, QWidget

from plugins.qt_frontend.utils.diff_html import DiffHtmlGenerator
from plugins.qt_frontend.utils.input_context import read_context
from plugins.qt_frontend.widgets.diff_review_bridge import ReviewBridge
from plugins.qt_frontend.widgets.diff_review_tab import DiffReviewView
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.ui_helpers import generate_multi_file_diff_html
from tools.eol_guard import write_text_keep_eol


class Editor(QTextEdit):
    files_dropped = pyqtSignal(list)


@pytest.fixture
def review(qtbot, tmp_path):
    if not servo_host_path():
        pytest.skip("需要构建 drifox-servo-host")
    host = QWidget()
    qtbot.addWidget(host)
    host.input_area = Editor(host)
    host.get_current_window = lambda: host
    host._current_session_id = "s"
    added = []
    host.input_area.files_dropped.connect(added.extend)
    view = DiffReviewView(host, tmp_path.resolve(), lambda page: ReviewBridge(host, host, "s", page))
    view.resize(740, 410)
    view.show()

    def evaluate(script):
        results = []
        view.runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    def load(report):
        with qtbot.waitSignal(view.loadFinished, timeout=30000):
            view.load_report(report)
        qtbot.waitUntil(lambda: evaluate("!!document.querySelector('.line-action')"), timeout=5000)
        evaluate("window.pick = s => document.querySelector(s); window.tap = s => pick(s).click()")
        return evaluate

    return load, view, host, added


def test_wrapped_review_does_not_scroll_horizontally(review):
    load, view, *_ = review
    view.resize(328, 410)
    patch = (
        '--- a/plugin.json\n+++ b/plugin.json\n@@ -1,6 +1,8 @@\n'
        '     "exports": {\n'
        '       "host": {\n'
        '         "tool": [\n'
        '+          "service.qt_frontend:desktop_inspect",\n'
        '+          "service.qt_frontend:desktop_configure",\n'
        '           "service.qt_frontend:live_preview",\n'
        '           "service.qt_frontend:live_rebuild",\n'
        '           "service.qt_frontend:studio_edit"\n'
    )
    js = load(DiffHtmlGenerator.generate_html_report(patch, default_view="unified"))
    js("""window.wrapMetrics = selector => {
        const scroll = pick('.diff-scroll'), code = pick(selector);
        return [scroll.scrollWidth - scroll.clientWidth, code.scrollWidth - code.clientWidth,
            Math.round(code.offsetHeight / parseFloat(getComputedStyle(code).lineHeight)), code.textContent];
    };""")
    unified = "wrapMetrics('[data-type=added] .du-code')"
    split = "wrapMetrics('.ds-pair.add .ds-side:last-child .ds-code')"
    for layout, metrics in (("unified", unified), ("split", split), ("unified", unified)):
        js(f"tap('#btn-{layout}')")
        overflow, code_overflow, lines, text = js(metrics)
        assert overflow == code_overflow == 0, (layout, overflow, code_overflow, lines)
        assert lines > 1
        assert text == '          "service.qt_frontend:desktop_inspect",'
    js("tap('.wrap')")
    _, code_overflow, lines, _ = js(unified)
    assert code_overflow > 0
    assert lines == 1
    js("tap('.wrap')")
    assert js(unified)[:2] == [0, 0]


def test_windowed_review_navigation(review, qtbot):
    load, view, host, added = review
    patch = "--- a/a.py\n+++ b/a.py\n@@ -1,1500 +1,1500 @@\n"
    patch += "".join(f"-old_{i}\n+new_{i}\n" for i in range(1, 1501))
    patch += "--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-before\n+second\n"
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    assert js("document.querySelectorAll('.du-row').length") < 100
    assert js("pick('.counts').textContent") == "+1500 −1500"
    js("tap('.counts'); tap('.path-picker'); tap('.progress input')")
    assert js("pick('[data-target=file-0]').hidden")
    js("tap('.progress input'); tap('.path-picker'); tap('.more'); tap('.jump')")
    js("""window.searchFor = value => { const q = pick('.find-bar input'); q.value=value;
           q.dispatchEvent(new Event('input')); }; searchFor(':1200')""")
    qtbot.waitUntil(lambda: js("pick('.hit .du-code')?.textContent === 'new_1200'"))
    center = js("pick('.diff-scroll').getBoundingClientRect().top+pick('.diff-scroll').clientHeight/2")
    assert js("pick('.hit').getBoundingClientRect().top") == pytest.approx(center, abs=2)
    js("tap('.close-find'); tap('#btn-split')")
    assert js("Array.from(document.querySelectorAll('.ds-code')).some(n=>n.textContent==='new_1200')")
    assert js("pick('.diff-scroll').scrollTop") > 28000
    js("tap('[data-target=file-1]'); tap('[data-target=file-0]')")
    assert js("pick('.diff-scroll').scrollTop") > 28000
    js("pick('.diff-scroll').scrollTop=pick('.diff-scroll').scrollHeight")
    qtbot.waitUntil(lambda: js("Array.from(document.querySelectorAll('.ds-code')).some(n=>n.textContent==='new_1500')"))
    js("tap('.more'); tap('.find'); tap('.scope-choice'); tap('.choice-menu button:nth-child(2)'); searchFor('second')")
    qtbot.waitUntil(lambda: js("pick('.path-file').textContent==='b.py'"))
    assert js("pick('.hit .ds-side:last-child .ds-code').textContent") == "second"
    js("tap('.close-find'); tap('[data-target=file-0]'); tap('.rail-marks button')")
    assert js("pick('.diff-scroll').scrollTop") < 60
    assert js("document.querySelectorAll('.ds-pair').length") < 100


def test_fold_and_range_comment(review, qtbot):
    load, view, host, added = review
    patch = "--- a/a.py\n+++ b/a.py\n@@ -1,32 +1,32 @@\n-old\n+new\n"
    patch += "".join(f" line_{i}\n" for i in range(2, 32)) + "-last\n+finish\n"
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    assert js("document.querySelectorAll('.fold-btn').length") == 1
    js("tap('.fold-btn button')")
    assert js("document.querySelectorAll('.du-row').length") == 21
    js("""window.line = n => Array.from(document.querySelectorAll('.du-num.line-action')).find(
        e=>e.title.startsWith('新版第 '+n+' 行'));
        line(1).click(); line(3).dispatchEvent(new MouseEvent('click',{bubbles:true,shiftKey:true}))""")
    assert js("pick('.review-note strong').textContent") == "新版第 1–3 行"
    js("tap('.range-tools button:nth-child(4)'); tap('#btn-split')")
    assert "检查" in js("pick('.diff-split textarea').value")
    js("tap('button[type=submit]')")
    qtbot.waitUntil(lambda: len(added) == 1)
    assert "> new\n> line_2\n> line_3" in read_context(added[0])
    assert host.input_area.toPlainText() == ""
    js("tap('.change-nav .next'); tap('.change-nav .next')")
    assert js("pick('.change-nav output').textContent") == "2/2"


def snapshots(root):
    target, backup, after = root / "file.py", root / "a.bak", root / "a.after.bak"
    write_text_keep_eol(backup, "old\nstable\nend", default="\r\n")
    write_text_keep_eol(after, "first\nsecond\nstable\nlast", default="\r\n")
    write_text_keep_eol(target, after.read_text(), default="\r\n")
    operations = [{"file_path": str(target), "backup_path": str(backup)}]
    return target, backup, after, generate_multi_file_diff_html(operations)


def test_confirmed_block_undo_review(review, qtbot, tmp_path, monkeypatch):
    load, view, host, added = review
    target, backup, after, report = snapshots(tmp_path.resolve())
    confirmed = []
    monkeypatch.setattr(view.bridge, "_confirm", lambda *args: confirmed.append(args) or True)
    js = load(report)
    js("tap('.du-row[data-type=added] .line-action')")
    assert js("!!pick('.revert')")
    js("tap('.revert')")
    qtbot.waitUntil(lambda: target.read_bytes() == b"old\r\nstable\r\nlast")
    assert confirmed[0] == (target, 0, 1, 0, 2, True)
    qtbot.waitUntil(lambda: js("pick('.revert').textContent==='重新应用此处'"))
    js("tap('.revert')")
    qtbot.waitUntil(lambda: target.read_bytes() == after.read_bytes())
    assert backup.read_bytes() == b"old\r\nstable\r\nend"


def test_revert_rechecks_disk_and_session(qapp, tmp_path, monkeypatch):
    target, before, after, report = snapshots(tmp_path.resolve())
    host = QWidget()
    host._current_session_id = "s"
    host.get_current_window = lambda: host
    bridge = ReviewBridge(host, host, "s", host)
    bridge.project_root = tmp_path.resolve()
    bridge.bind_report(report)
    monkeypatch.setattr(bridge, "_confirm", lambda *_: True)
    name = str(target)
    assert bridge.toggleChange(str(Path(name).with_name("other.py")), 0, True)
    assert bridge.toggleChange(name, -1, True)
    host._current_session_id = "other"
    assert bridge.toggleChange(name, 0, True)
    host._current_session_id = "s"
    assert target.read_bytes() == after.read_bytes()
    assert bridge.toggleChange(name, 1, True) == ""
    assert target.read_bytes() == b"first\r\nsecond\r\nstable\r\nend"
    assert bridge.toggleChange(name, 0, True) == ""
    assert target.read_bytes() == before.read_bytes()
    assert bridge.toggleChange(name, 1, False) == ""
    assert target.read_bytes() == b"old\r\nstable\r\nlast"
    monkeypatch.setattr(bridge, "_confirm", lambda *_: False)
    assert bridge.toggleChange(name, 0, False) == "已取消"
    monkeypatch.setattr(bridge, "_confirm", lambda *_: bool(write_text_keep_eol(target, "other")))
    assert "其他改动" in bridge.toggleChange(name, 0, False)
    assert target.read_bytes() == b"other"
    write_text_keep_eol(before, "changed")
    assert "快照" in bridge.toggleChange(name, 0, False)
    bridge.bind_report(str(report))
    assert not bridge.reversibleFiles


def test_eviction_and_drag_preserve_comment(review):
    load, view, host, added = review
    patch = "".join(f"--- a/{i}.py\n+++ b/{i}.py\n@@ -1 +1,2 @@\n-old\n+one\n+two\n" for i in range(6))
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    js("""window.goFile = i => tap('[data-target=file-'+i+']'); goFile(1);
        const numbers = document.querySelectorAll('#file-1 .du-row[data-type=added] .line-action');
        numbers[0].dispatchEvent(new MouseEvent('mousedown',{bubbles:true,button:0}));
        numbers[1].dispatchEvent(new MouseEvent('mouseup',{bubbles:true,button:0}));
        pick('#file-1 textarea').value='keep';
        goFile(2); goFile(3); goFile(4); goFile(5)""")
    assert js("pick('#file-1').children.length") == 0
    js("tap('#btn-split'); goFile(1)")
    assert js("pick('#file-1 .diff-split textarea').value") == "keep"
    assert js("pick('#file-1 .review-note strong').textContent") == "新版第 1–2 行"
    js("goFile(2); tap('#btn-unified'); goFile(1)")
    assert js("pick('#file-1 .diff-unified textarea').value") == "keep"
    assert js("document.querySelectorAll('#file-1 .review-note').length") == 1


def test_wrapped_rows_and_deep_search(review, qtbot):
    load, view, host, added = review
    patch = "--- a/text.txt\n+++ b/text.txt\n@@ -0,0 +1,500 @@\n"
    patch += "".join(f"+{i} " + ("wrap " * 56) + "\n" for i in range(1, 501))
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    js("""tap('.more'); tap('.jump');
        const q=pick('.find-bar input'); q.value=':310'; q.dispatchEvent(new Event('input'))""")
    qtbot.waitUntil(lambda: js("pick('.hit .line-action')?.textContent==='310'"))
    qtbot.wait(150)
    assert js("pick('.hit').getBoundingClientRect().top") == pytest.approx(245, abs=30)
    js("tap('.close-find'); tap('#btn-split')")
    qtbot.wait(100)
    assert js("""Array.from(document.querySelectorAll('.ds-num')).some(el=>el.textContent==='310' &&
        el.getBoundingClientRect().top>30 && el.getBoundingClientRect().top<400)""")
    js("pick('.diff-scroll').scrollTop=pick('.diff-scroll').scrollHeight")
    qtbot.waitUntil(lambda: js("Array.from(document.querySelectorAll('.ds-num')).some(el=>el.textContent==='500')"))
    js("pick('.diff-scroll').scrollTop=0")
    qtbot.waitUntil(lambda: js("Array.from(document.querySelectorAll('.ds-num')).some(el=>el.textContent==='1')"))


def test_revert_refuses_untrusted_locations_and_working_tree(qapp, tmp_path, monkeypatch):
    root = tmp_path.resolve()
    target, before, after, report = snapshots(root)
    host = QWidget()
    host._current_session_id = "s"
    host.get_current_window = lambda: host
    bridge = ReviewBridge(host, host, "s", host)
    bridge.bind_report(report)
    monkeypatch.setattr(bridge, "_confirm", lambda *_: pytest.fail("不应发起确认"))
    bridge.project_root = root / "outside"
    bridge.project_root.mkdir()
    assert bridge.toggleChange(str(target), 0, True)
    bridge.project_root = root
    ops = [{"file_path": str(target), "backup_path": str(before)}]
    bridge.bind_report(generate_multi_file_diff_html(ops, working_tree=True))
    assert not bridge.reversibleFiles
    assert target.read_bytes() == after.read_bytes()
    after.unlink()
    bridge.bind_report(generate_multi_file_diff_html(ops, fallback_to_disk=True))
    assert not bridge.reversibleFiles


@pytest.mark.parametrize("width,height", [(482, 500), (330, 310), (468, 205)])
def test_inline_dropdown_geometry_and_keyboard(review, qtbot, width, height):
    load, view, host, added = review
    view.resize(width, height)
    js = load(
        DiffHtmlGenerator.generate_html_report(
            "--- a/z.txt\n+++ b/z.txt\n@@ -1 +1 @@\n-old\n+new\n--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-left\n+right\n"
        )
    )
    js("""window.box = s => pick(s).getBoundingClientRect();
        window.fits = s => {
            const button=box(s), menu=box('.choice-menu');
            return menu.width>0 && menu.height>0 && menu.left>=0 && menu.right<=innerWidth &&
                menu.top>=0 && menu.bottom<=innerHeight &&
                (Math.abs(menu.top-button.bottom)<=5 || Math.abs(menu.bottom-button.top)<=5) &&
                menu.left<button.right && menu.right>button.left;
        };
        tap('.more'); tap('.find')""")
    assert js("document.querySelectorAll('select').length") == 0
    assert js("""box('.find-field').right+5<=box('.scope-choice').left ||
                 box('.find-field').bottom+2<=box('.scope-choice').top""")
    x, y = js(
        "[(box('.scope-choice').left+box('.scope-choice').right)/2,(box('.scope-choice').top+box('.scope-choice').bottom)/2]"
    )
    qtbot.mouseClick(view, Qt.LeftButton, pos=QPoint(round(x), round(y)))
    qtbot.waitUntil(lambda: js("!pick('.choice-menu').hidden"))
    assert js("fits('.scope-choice')")
    assert not view._dialogs
    qtbot.keyClick(view, Qt.Key_Down)
    qtbot.keyClick(view, Qt.Key_Return)
    qtbot.waitUntil(lambda: js("pick('.scope-choice').textContent==='全部文件'"))
    assert js("pick('.choice-menu').hidden && !pick('.find-bar').hidden")
    js("tap('.path-picker'); tap('.sort-choice')")
    assert js("fits('.sort-choice')")
    js("tap('.choice-menu button:nth-child(3)')")
    assert js("pick('.tree-item').dataset.target") == "file-1"
    assert js("box('.file-menu').height>0 && pick('.choice-menu').hidden")
    js("tap('.sort-choice')")
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.waitUntil(lambda: js("pick('.choice-menu').hidden"))
    assert js("box('.file-menu').height>0")


@pytest.mark.parametrize("prefix,kind", [("+", "add"), ("-", "del")])
def test_rail_spans_whole_change_and_targets_clicked_line(review, qtbot, prefix, kind):
    load, view, host, added = review
    view.resize(482, 500)
    hunk = "@@ -0,0 +1,500 @@" if prefix == "+" else "@@ -1,500 +0,0 @@"
    patch = "--- a/main.py\n+++ b/main.py\n" + hunk + "\n" + "".join(f"{prefix}x = {i}\n" for i in range(500))
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    assert js("pick('.rail-marks').childElementCount") == 1
    assert js(f"pick('.rail .{kind}').offsetHeight===pick('.rail').offsetHeight")
    js("""const mark=pick('.rail button'), rect=mark.getBoundingClientRect();
        mark.dispatchEvent(new MouseEvent('click',{bubbles:true,clientY:rect.top+.8*rect.height}))""")
    qtbot.waitUntil(lambda: js("pick('.diff-scroll').scrollTop > 9000"))
    assert js("Array.from(document.querySelectorAll('.line-action')).some(el=>el.textContent==='400')")
    js("tap('#btn-split')")
    assert js(f"pick('.rail .{kind}').offsetHeight===pick('.rail').offsetHeight")


def test_rail_marks_align_with_rendered_rows(review):
    load, view, host, added = review
    patch = "--- a/a.txt\n+++ b/a.txt\n@@ -1,3 +1,5 @@\n-old\n+new\n+added\n+extra\n same\n-removed\n+last\n"
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    # 轨道标记按正文实际像素定位：改动块与对应行上下对齐，而不是按行数均分整条轨道。
    js("""window.railAligned = () => {
        const split = !pick('.diff-split').style.display;
        const selector = {add: split ? '.ds-pair.add' : '.du-row[data-type=added]',
            del: split ? '.ds-pair.del' : '.du-row[data-type=deleted]', mod: '.ds-pair.mod'};
        const marks = Array.from(document.querySelectorAll('.rail button'));
        return marks.length > 0 && marks.every(mark => {
            const kind = mark.classList.contains('add') ? 'add' : mark.classList.contains('del') ? 'del' : 'mod';
            const id = Number(mark.dataset.change);
            const own = Array.from(document.querySelectorAll(selector[kind]))
                .filter(row => row._row.change?.id === id);
            if (!own.length) return false;
            const m = mark.getBoundingClientRect();
            const first = own[0].getBoundingClientRect(), last = own[own.length-1].getBoundingClientRect();
            return Math.abs(m.top-first.top) < 1.5 && Math.abs(m.bottom-last.bottom) < 1.5;
        });
    }""")
    assert js("railAligned()")
    js("tap('#btn-split')")
    assert js("railAligned()")


def test_rail_marks_follow_wrapped_rows(review):
    load, view, host, added = review
    view.resize(330, 620)
    patch = (
        "--- a/a.py\n+++ b/a.py\n@@ -169,7 +169,9 @@\n"
        " def _eligible_directory(root, args):\n"
        '     if "include" not in args:\n'
        "+        # Keep the default traversal bounded so generated or vendored trees are not scanned.\n"
        '+        return "max_entries" in args and os.path.isdir(root)\n'
        '     suffix = args["include"][1:]\n'
        "     total = count = 0\n"
        "     with os.scandir(root) as entries:\n"
    )
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    # 窄宽度下改动行自动换行，轨道标记仍贴合改动块的实际像素范围，不随视口拉伸。
    assert js("""(() => {
        const rows = Array.from(document.querySelectorAll('.du-row[data-type=added]'));
        const mark = pick('.rail .add').getBoundingClientRect();
        const first = rows[0].getBoundingClientRect(), last = rows[rows.length-1].getBoundingClientRect();
        const bottom = pick('.rail').getBoundingClientRect().bottom;
        return rows.length === 2 && last.height > 30 &&
            Math.abs(mark.top-first.top) < 1.5 && Math.abs(mark.bottom-last.bottom) < 1.5 &&
            bottom-mark.bottom > 40;
    })()""")


def test_rail_marks_scale_with_scroll_height(review, qtbot):
    load, view, host, added = review
    view.resize(482, 500)
    patch = "--- a/a.py\n+++ b/a.py\n@@ -1,240 +1,240 @@\n"
    patch += "".join(f"-old_{i}\n+new_{i}\n ctx_{i}_a\n ctx_{i}_b\n ctx_{i}_c\n" for i in range(1, 61))
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    # 内容超过视口时，轨道标记与滚动条滑块共用 scrollHeight 坐标；未挂载的远处改动也能点击定位。
    assert js("""(() => {
        const scroll = pick('.diff-scroll'), rail = pick('.rail');
        const mark = document.querySelector('.rail button[data-change="30"].del');
        const expected = (8 + 30*5*25) * rail.clientHeight / scroll.scrollHeight;
        return Math.abs(mark.getBoundingClientRect().top - rail.getBoundingClientRect().top - expected) < 2;
    })()""")
    js("""const mark = document.querySelector('.rail button[data-change="30"].del'), rect = mark.getBoundingClientRect();
        mark.dispatchEvent(new MouseEvent('click',{bubbles:true,clientY:rect.top+rect.height/2}))""")
    qtbot.waitUntil(lambda: js("pick('.current-line .du-code')?.textContent === 'old_31'"))
    assert js("pick('.diff-scroll').scrollTop") > 0


@pytest.mark.parametrize("light", [True, False])
def test_review_controls_share_system_icons(review, qtbot, light):
    load, view, *_ = review
    view.resize(482, 410)
    js = load(DiffHtmlGenerator.generate_html_report("--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+new\n", light=light))
    js("tap('.more'); tap('.find')")
    boxes = js("""Array.from(document.querySelectorAll('.view-bar i, .find-bar i'), node => {
        const box = node.getBoundingClientRect();
        const style = getComputedStyle(node);
        return [box.x,box.y,box.width,box.height,style.backgroundImage.includes('data:image/svg+xml'),
                document.elementFromPoint(box.x + box.width/2, box.y + box.height/2) === node.parentElement];
    })""")
    assert len(boxes) >= 13
    assert all(14 <= w <= 18 and h == w and embedded and clickable for x, y, w, h, embedded, clickable in boxes)

    def painted():
        image = view._image
        if image.isNull():
            return False
        # 透明 Servo 页面上，实际栅格化的图标必须覆盖按钮底色，不能只有透明点击区域。
        sx, sy = image.width() / view.width(), image.height() / view.height()
        for x, y, w, h, *_ in boxes:
            colors = [
                image.pixelColor(px, py)
                for px in range(round(x * sx), round((x + w) * sx))
                for py in range(round(y * sy), round((y + h) * sy))
            ]
            if not any(c.alpha() > 35 and (c.red() < 125 if light else c.red() > 150) for c in colors):
                return False
        return True

    qtbot.waitUntil(painted, timeout=5000)
    js("tap('#btn-split'); tap('.case'); tap('.scope-choice')")
    assert js("pick('#btn-split').classList.contains('active') && pick('.case').getAttribute('aria-pressed')==='true'")
    assert js("!pick('.choice-menu').hidden")
