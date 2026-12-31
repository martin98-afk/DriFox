"""点击深处会话不应重置滚动条。检验实际 Web 视图、增量协议及虚拟列表占位。"""

from pathlib import Path

import pytest

from tests.widgets.history_web_harness import history as history


def _sessions(count=100):
    return [
        {
            "session_id": f"s{i:03d}",
            "title": f"会话 {i}",
            "last_time": "2026-09-19 10:00:00",
            "message_count": i,
            "project": "默认项目",
            "preview": "x" * 40,
        }
        for i in range(count)
    ]


def _prepare(history, current=""):
    history.page._preferences["layout"] = "merged"
    history.refresh(_sessions(), current)
    assert history.js("list.isVirtual()")
    history.js("""
        const viewport = host.querySelector('.viewport');
        const spacer = host.querySelector('.spacer');
        const updates = [], patches = [];
        const update = list.update, patch = list.patch;
        list.update = (...args) => {updates.push(args[0].length); return update(...args)};
        list.patch = (...args) => {patches.push(args[1].id); return patch(...args)};
        function more() {
            list.scrollToIndex(list.items.findIndex(r=>r.kind==='more'));
            row('more').firstElementChild.click();
        }
    """)


def _bottom(history):
    history.js("more(); more(); list.scrollToIndex(list.items.length-1)")
    assert history.js("recentLimit") == 30
    before = history.js("host.scrollTop")
    assert before > 1000
    return before


def test_click_below_after_load_more_keeps_scroll(history):
    _prepare(history)
    before = _bottom(history)
    selected = []

    def select(session_id, **kwargs):
        selected.append(session_id)
        history.snapshot["session_id"] = session_id
        return True

    history.api["session.manage"] = {"select": select}
    reply = history.dispatch("row('history','s087')._parts.b.click()")
    assert selected == ["s087"]
    assert reply["ok"] and reply["delta"]["id"] == "s087"
    history.emit("delta", reply["delta"])
    assert history.js("host.scrollTop") == before
    assert history.js("row('history','s087').classList.contains('current')")


def test_click_records_uses_fast_path(history):
    _prepare(history)
    history.refresh(_sessions(), "s042")
    assert history.events == ["data", "delta"]
    assert history.js("updates") == []
    assert history.js("patches") == ["s042"]
    assert history.js("host.contains(viewport) && host.contains(spacer)")


def test_highlight_moves_to_clicked_record(history):
    _prepare(history, "s000")
    assert history.js("row('history','s000').classList.contains('current')")
    history.refresh(_sessions(), "s005")
    assert history.js("row('history','s005')._parts.b.getAttribute('aria-current')") == "true"
    assert not history.js("row('history','s000').classList.contains('current')")
    assert history.js("updates") == []
    assert history.js("patches") == ["s000", "s005"]


@pytest.mark.parametrize(
    ("mutate", "check"),
    [
        (lambda d: d.pop(), "!list.items.some(r=>r.id==='s099')"),
        (lambda d: d[3].update(pinned=True), "row('history','s003')._item.zone==='pins'"),
        (lambda d: d[10].update(title="改名了"), "row('history','s010')._parts.captionText.textContent==='改名了'"),
    ],
)
def test_structural_change_still_rebuilds(history, mutate, check):
    """删除、置顶或标题排序发生变化时要更新投影，并真正更换显示内容。"""
    history.page._preferences["sort"] = "title"
    _prepare(history)
    assert not history.js(check)
    data = _sessions()
    mutate(data)
    history.refresh(data, "s000")
    assert history.js("updates")
    history.js("list.scrollToIndex(list.items.findIndex(r=>r.id==='s010'))")
    assert history.js(check)


def test_preview_and_count_change_still_fast_path(history):
    _prepare(history)
    history.js("list.scrollToIndex(30); const oldRow = row('history','s030')")
    data = _sessions()
    data[30].update(preview="更新后的预览", message_count=999)
    history.refresh(data, "s030")
    assert history.js("updates") == []
    assert history.js("oldRow === row('history','s030')")
    assert history.js("oldRow._parts.b.getAttribute('aria-description')") == "更新后的预览"


def test_rebuild_path_keeps_scroll_position(history):
    _prepare(history)
    before = _bottom(history)
    data = _sessions()
    # 同时移动两条旧记录，避开单条移到列表头的增量回放路径。
    data[33].update(last_time="2026-09-19 11:00:00")
    data[41].update(last_time="2026-09-19 12:00:00")
    data.sort(key=lambda s: s["last_time"], reverse=True)
    history.refresh(data, "s087")
    assert history.js("list.items.find(r=>r.kind==='history').id") == "s041"
    assert history.events[-1] == "data"
    assert history.js("host.contains(viewport) && host.contains(spacer)")
    assert history.js("host.scrollTop") == before


def test_anchor_released_after_render(history):
    """删除后占位高度要跟着缩小，回到短列表时释放整个虚拟视口。"""
    _prepare(history)
    history.js("more()")
    before = history.js("host.scrollHeight")
    history.refresh(_sessions(99), "s000")
    assert before > 0 and history.js("host.scrollHeight") == before - history.js("rowHeight()")
    history.refresh(_sessions(3), "s000")
    assert not history.js("list.isVirtual() || host.contains(spacer) || host.contains(viewport)")
    assert history.js("host.scrollTop") == 0
    assert not history.js("host.style.minHeight")
    assert history.js("nodes().filter(n=>n._item.kind==='history').length") == 3


def test_source_guards():
    ui = Path(__file__).resolve().parents[2] / "plugins" / "history-manager" / "ui"
    web = (ui / "history_web_page.py").read_text(encoding="utf-8")
    view = (ui / "view.js").read_text(encoding="utf-8")
    kit = (ui / "webui" / "kit_js.py").read_text(encoding="utf-8")
    assert "def _history_update" in web and "def _text_edits" in web
    assert "function applyDelta(" in view and "function patchProjected(" in view
    assert "if (previous) patchProjected('history'" in view
    assert "spacer.style.height = (items.length * rowHeight)" in kit
    assert "if (spacer) spacer.remove()" in kit and "if (viewport) viewport.remove()" in kit
