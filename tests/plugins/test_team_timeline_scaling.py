"""团队看板历史、泳道提示、分页与成员活动快照回归。"""

from concurrent.futures import Future
from importlib import import_module
from types import SimpleNamespace

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QStyleOptionViewItem


def _mail(mid, sender, target, created, start, end=None):
    history = [{"status": "running", "at": start}]
    if end:
        history.append({"status": "done", "at": end})
    return {"id": mid, "from_window": sender, "to_window": target, "created_at": created, "status_history": history}


def test_lane_model_does_not_mutate_shared_members_on_increment():
    flow = import_module("plugins.team-board.ui.flow")
    model = flow.FlowModel()
    lanes = {"a": "leader"}
    model.apply(lanes, True, [], {})
    model.apply(lanes, False, [], {"a": [_mail("m", "outside", "a", 1, 2, 3)]})
    assert lanes == {"a": "leader"}
    assert model.name_at(model.columns["outside"]) == "outside"
    model.apply({"b": "new"}, True, [], {})
    assert model.name_at(2) == "new" and not model.name_at(3)
    assert not model.span_at(2, "a")


def test_lane_tooltip_follows_hovered_member_during_another_members_event(qtbot, monkeypatch):
    board = import_module("plugins.team-board.ui.board").TeamBoard()
    qtbot.addWidget(board)
    appearance = import_module("plugins.team-board.ui.appearance")
    model = board.flow_model
    model.apply(
        {"a": "leader", "b": "build"},
        True,
        [],
        {"a": [_mail("x", "b", "a", 1, 2, 7)], "b": [_mail("y", "a", "b", 3, 4)]},
    )
    shown = []
    monkeypatch.setattr(appearance.QToolTip, "showText", lambda pos, text, *args: shown.append(text))
    event = SimpleNamespace(globalPos=QPoint)
    option = QStyleOptionViewItem()
    delegate = board.flow.itemDelegate()
    # 第三行是发给 b 的邮件，此时 a 正在处理，b 尚未开始。
    for window in ("b", "a"):
        delegate.helpEvent(event, board.flow, option, model.index(2, model.columns[window]))
        if window == "b":
            assert not shown
    assert len(shown) == 1 and "跨 4 行" in shown[0]


def test_older_mail_control_follows_async_pages(qtbot):
    board = import_module("plugins.team-board.ui.board").TeamBoard(context={"team_run_id": "run"})
    qtbot.addWidget(board)
    board.tabs.setCurrentIndex(1)
    assert board.controls.isHidden()
    board._accept(({}, True, [], {}, True))
    assert board.older_button.isVisibleTo(board)
    board._accept(({}, False, [], {}, False))
    assert board.controls.isHidden()


def test_loading_more_history_does_not_accelerate_task_polling(qtbot):
    board = import_module("plugins.team-board.ui.board").TeamBoard(context={"team_run_id": "run"})
    qtbot.addWidget(board)
    board.tabs.setCurrentIndex(1)
    board._accept(({}, True, [], {}, True))
    assert board._load_more
    board.tabs.setCurrentIndex(0)
    board._future = Future()
    board._future.set_result(({"run_id": "run", "label": "", "items": None}, None))
    board._poll()
    assert board._timer.interval() == 1000


def test_member_drawer_reads_one_fresh_activity_snapshot_per_refresh(monkeypatch):
    from drifox_zero import sdk

    drawer = import_module("plugins.system-team.ui.drawer")
    members = [{"window_id": str(i), "agent_name": "build"} for i in range(32)]
    monkeypatch.setattr(drawer, "_team_reader", lambda: SimpleNamespace(get_members=lambda run_id: members))
    monkeypatch.setattr(drawer, "_permission_reader", lambda: None)
    current = SimpleNamespace(
        _ai_state="thinking",
        session_manager=SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="0")),
    )
    controller = drawer.TeamDrawers(SimpleNamespace(get_current_window=lambda: current))
    seen = []
    snapshot = {"0": "question", "1": "error"}

    def states():
        seen.append(1)
        return snapshot

    monkeypatch.setattr(sdk, "caps_for", lambda *args, **kwargs: {"states": states})
    rows = controller._member_rows("run")
    assert [member.state for member in rows[:3]] == ["thinking", "error", "idle"]
    assert snapshot["0"] == "question"
    current._ai_state = "idle"
    snapshot.pop("1")
    assert [member.state for member in controller._member_rows("run")[:3]] == ["question", "idle", "idle"]
    assert len(seen) == 2


def test_origin_drawer_groups_teams_by_one_snapshot(monkeypatch):
    from drifox_zero import sdk

    drawer = import_module("plugins.system-team.ui.drawer")
    current = SimpleNamespace(
        session_manager=SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="s"))
    )
    controller = drawer.TeamDrawers(SimpleNamespace(get_current_window=lambda: current))
    reader = SimpleNamespace(
        is_team_member=lambda sid: False,
        origin_runs=lambda sid: {"one": {}, "two": {}},
        get_members=lambda run_id: [{"window_id": run_id + suffix} for suffix in ("1", "2")],
        get_leader_window_id=lambda run_id: run_id + "1",
    )
    monkeypatch.setattr(drawer, "_team_reader", lambda: reader)
    runs, seen = {}, []
    monkeypatch.setattr(
        drawer, "OriginDrawer", lambda parent: SimpleNamespace(bind=lambda sid, data: runs.update(data))
    )

    def states():
        seen.append(1)
        return {"one1": "thinking", "two1": "error", "two2": "question"}

    monkeypatch.setattr(sdk, "caps_for", lambda *args, **kwargs: {"states": states})
    controller.resolve(current)
    assert list(runs) == ["two", "one"]
    assert [info["state"] for info in runs.values()] == ["待确认", "思考中"]
    assert len(seen) == 1


def test_null_history_in_legacy_mail_keeps_original_event():
    model = import_module("plugins.team-board.ui.flow").FlowModel()
    model.apply({}, True, [], {"x": [{"id": "m", "to_window": "x", "status_history": None}]})
    assert model.rowCount() == 1 and not model.spans


def test_lane_history_memory_scales_with_intervals_not_covered_cells():
    import tracemalloc

    model = import_module("plugins.team-board.ui.flow").FlowModel()
    lanes = {str(i): str(i) for i in range(64)}
    mails = {wid: [_mail(wid, "0", wid, 1, 2, 1000)] for wid in lanes}
    mails["0"].extend({"id": f"r{i}", "to_window": "0", "created_at": 3 + i} for i in range(512))
    already_tracing = tracemalloc.is_tracing()
    if not already_tracing:
        tracemalloc.start()
    try:
        start = tracemalloc.get_traced_memory()[0]
        model.apply(lanes, True, [], mails)
        retained = tracemalloc.get_traced_memory()[0] - start
    finally:
        if not already_tracing:
            tracemalloc.stop()
    assert model.rowCount() == 704 and all(model.span_at(350, wid) for wid in lanes)
    # 按格子展开 64 个跨越约 576 行的区间会额外常驻 4 MB 以上。
    assert retained < 2 * 1024 * 1024


def test_lane_band_clipping_after_scroll_and_overlap(qtbot):
    appearance = import_module("plugins.team-board.ui.appearance")
    view = appearance.LaneView(None)
    qtbot.addWidget(view)
    model = appearance.FlowModel(view)
    view.setModel(model)
    mails = [_mail(str(i), "a", "a", i * 10 + 1, i * 10 + 2, i * 10 + 3) for i in range(50)]
    model.apply({"a": "A"}, True, [], {"a": mails})
    view.resize(600, 180)
    view.show()
    bar = view.verticalScrollBar()
    viewport = view.viewport()
    qtbot.waitUntil(lambda: bar.maximum() > 0)

    def bands():
        return [
            (top, bottom, ended)
            for _, _, _, top, bottom, _, ended in view._bands(model, view.horizontalHeader(), viewport)
        ]

    for offset in (0, bar.maximum() // 2, bar.maximum()):
        bar.setValue(offset)
        expected = []
        for span in model.spans:
            top = max(0, view.rowViewportPosition(span.first))
            bottom = min(viewport.height(), view.rowViewportPosition(span.last) + view.rowHeight(span.last))
            if bottom - top >= 10:
                expected.append((top, bottom, True))
        assert bands() == expected and expected
    model.apply({"a": "A"}, False, [], {"a": [_mail("active", "a", "a", 1, 2.5)]})
    bar.setValue(bar.maximum() // 2)
    assert bands() == [(0, viewport.height(), False)]


def test_lane_band_clipping_after_horizontal_scroll_and_reorder(qtbot):
    appearance = import_module("plugins.team-board.ui.appearance")
    view = appearance.LaneView(None)
    qtbot.addWidget(view)
    model = appearance.FlowModel(view)
    view.setModel(model)
    lanes = {str(i): str(i) for i in range(32)}
    model.apply(lanes, True, [], {wid: [_mail(wid, "0", wid, 1, 2, 3)] for wid in lanes})
    header = view.horizontalHeader()
    header.hideSection(4)
    header.moveSection(31, 2)
    view.resize(600, 180)
    view.show()
    bar = view.horizontalScrollBar()
    viewport = view.viewport()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    view.scrollTo(model.index(63, 0), view.PositionAtCenter)
    for direction in (Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft):
        view.setLayoutDirection(direction)
        for offset in (0, bar.maximum() // 2, bar.maximum()):
            bar.setValue(offset)
            expected = {
                col
                for col in model.columns.values()
                if not header.isSectionHidden(col)
                and -header.sectionSize(col) < header.sectionViewportPosition(col) < viewport.width()
            }
            assert {b[0] for b in view._bands(model, header, viewport)} == expected and expected
