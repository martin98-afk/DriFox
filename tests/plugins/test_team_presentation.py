"""A single scoped, JSON-only team presentation used by Worker and native Qt."""
import json
from copy import deepcopy
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

from drifox_zero.testing import PluginTestRuntime

p = import_module("plugins.system-team.services.presentation")
delivery = import_module("plugins.tool_backend.team.delivery")


def raw(sid="leader"):
    member = lambda mid, role: dict(window_id=mid, agent_name=role, capability={"private": "deny-copy"})
    row = dict(members=[member("build-a", "build"), member("leader", "leader"),
                        member("build-b", "build")], states={"build-a": "question", "leader": "idle"},
               leader="leader", origin="origin", info={"label": "Demo", "reply": "done", "private": "deny-copy"})
    return dict(run_id="run" if sid != "origin" else "", runs={"run": row},
                progress={"run_id": "run", "version": 1, "total": 2, "completed": 1, "blocked": 0})


def test_projection_stable_json_identity_and_private_fields():
    source = raw()
    before = deepcopy(source)
    dto = p.project(source, "leader")
    assert source == before
    assert dto["feature_id"] == "team.members"
    assert dto["run_id"] == "run" and dto["session_id"] == "leader"
    members = dto["runs"]["run"]["members"]
    assert [m["window_id"] for m in members] == ["leader", "build-a", "build-b"]
    assert len({m["name"] for m in members}) == 3
    assert members[1]["state"] == "question"
    assert "private" not in json.dumps(dto) and "capability" not in json.dumps(dto)
    assert p.project(source, "unrelated")["runs"] == {}


def test_origin_navigation_and_closed_result_are_distinct():
    source = raw("origin")
    other = deepcopy(source["runs"]["run"]); other["origin"] = "different"
    source["runs"]["foreign"] = other
    closed = dict(members=[], states={}, leader="stale", origin="origin",
                  info={"label": "closed", "reply": "receipt"})
    source["runs"]["closed"] = closed
    dto = p.project(source, "origin")
    assert set(dto["runs"]) == {"run", "closed"}
    assert dto["runs"]["run"]["entry_member"] == "leader"
    assert not dto["runs"]["closed"]["entry_member"]
    rows = p.origin_rows(dto)
    assert list(rows) == ["run", "closed"]
    assert rows["run"]["urgent"] and rows["run"]["status"] == "question"
    assert rows["closed"]["status"] == "closed"


def test_worker_adds_dto_without_changing_original_view():
    source = raw()
    row = source["runs"]["run"]
    manager = SimpleNamespace(get_member_run_id=lambda sid: "run", get_members=lambda **_: row["members"],
                              get_leader_window_id=lambda **_: row["leader"], origin_session=lambda _: "origin",
                              get_team_progress=lambda _: source["progress"])
    svc = SimpleNamespace(snapshot=lambda _: {"running": False, "queued": False})
    dto = delivery.team_view(manager, svc, "leader", set())
    assert dto["runs"]["run"]["members"] == row["members"]
    assert dto["presentation"] == p.project(dto, "leader")
    assert "capability" not in json.dumps(dto["presentation"])


def test_stock_qt_consumes_worker_projection_without_reinterpreting_raw(qtbot):
    from PyQt5.QtWidgets import QWidget

    drawer = import_module("plugins.system-team.ui.drawer")
    host = QWidget()
    qtbot.addWidget(host)
    ctl = drawer.TeamDrawers(host)
    ctl._sid = "leader"
    snap = raw()
    projected = p.project(snap, "leader")
    ctl._snapshot = {"presentation": projected, "runs": {}, "run_id": "bad-raw"}
    assert ctl._projected_view("leader") is projected
    assert ctl._member_run_id("leader") == "run"
    assert ctl._member_run_id("other") == ""
    ctl.dispose()


def test_declared_zero_projector_service_is_local_data_only():
    plugin = Path(__file__).resolve().parents[2] / "plugins/system-team"
    with PluginTestRuntime(plugin) as runtime:
        api = runtime["system-team:presentation"]
        assert api("describe")["id"] == "team.members"
        assert api("project", snapshot=raw(), session_id="leader") == p.project(raw(), "leader")


def test_backend_projection_matches_legacy_optional_ui_on_origin_and_member_snapshots():
    from plugins.tool_backend.team.presentation import project

    for sid in ("leader", "origin", "unrelated", ""):
        snapshot = raw(sid)
        snapshot["runs"]["closed"] = dict(members=[], origin="origin", info={"reply": "receipt"})
        assert project(snapshot, sid) == p.project(snapshot, sid)
