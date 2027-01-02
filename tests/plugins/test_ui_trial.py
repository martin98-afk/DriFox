"""在临时数据根验证实际试制、热安装和回滚，不触碰真实用户目录。"""

import sys

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.extension_host.host import PluginHostService
from plugins.extension_host.managers.plugin_manager import PluginManager
from plugins.qt_frontend.ui_trial import UITrial
from tools.eol_guard import write_text_keep_eol as write

NAME = "studio-scratchpad"
ENTRY = """from PyQt5.QtWidgets import QLineEdit
from drifox_zero.sdk import caps_for

def register_ui(registry):
    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id="studio-scratchpad",
        widget_class=Editor,
        container="right",
        title="试用输入框",
    )

class Editor(QLineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.writer = caps_for("input.write", plugin="studio-scratchpad", surface="ui")
"""


@pytest.fixture
def project(tmp_path, monkeypatch, fresh_registry, qtbot):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    manager = PluginManager()
    manager._app_data_dir = tmp_path
    manager._initialized = True
    monkeypatch.setattr(PluginManager, "_instance", manager)
    monkeypatch.setattr(PluginHostService, "_instance", None)
    monkeypatch.setattr(PluginHostService, "_instance", PluginHostService())
    trial = UITrial()
    root = trial.work / NAME
    (root / "ui").mkdir(parents=True)
    (root / ".drifox-plugin").mkdir()
    write(
        root / ".drifox-plugin/plugin.json",
        (
            '{"name":"studio-scratchpad","api_version":2,"version":"0.1.0",'
            '"components":{"ui":true},"capabilities":["ui.slots","input.write"]}'
        ),
    )
    write(root / "ui/__init__.py", ENTRY)
    parent = QWidget()
    qtbot.addWidget(parent)
    try:
        yield trial, parent, root, tmp_path / "plugins" / NAME
    finally:
        trial.close()
        fresh_registry.unload_plugin(NAME)


def _confirm_install(session):
    from types import SimpleNamespace

    from plugins.qt_frontend.capabilities.ui_core import _plugin_trial

    factory = _plugin_trial(None, SimpleNamespace(plugin="plugin-hub", check_access=None))
    confirm = factory(review=session)
    confirm(session)


def test_scoped_live_ui_then_install_and_update(project, fresh_registry):
    trial, host, work, live = project
    widget = trial.load(host)
    module = widget.__class__.__module__
    widget.setText("试用")
    assert widget.text() == "试用" and widget.writer is None
    assert module in sys.modules
    assert not live.exists() and not fresh_registry.is_loaded(NAME)
    _confirm_install(trial)
    assert live.is_dir() and fresh_registry.is_loaded(NAME)
    assert fresh_registry.get_floating_cards()[NAME].widget_class is not type(widget)
    trial.close()
    assert module not in sys.modules
    write(live / "config.json", '{"pref":"keep"}')
    edit = UITrial(NAME)
    assert not (edit.work / NAME / "config.json").exists()
    assert edit.work / NAME != work
    new_code = ENTRY.replace("试用输入框", "改进版")
    write(edit.work / NAME / "ui/__init__.py", new_code)
    assert (live / "ui/__init__.py").read_text() == ENTRY
    try:
        edit.load(host)
        _confirm_install(edit)
        assert (live / "ui/__init__.py").read_text() == new_code
        assert (live / "config.json").read_text() == '{"pref":"keep"}'
        assert fresh_registry.get_floating_cards()[NAME].title == "改进版"
        assert next(edit.folder.glob("backup-*/ui/__init__.py")).read_text() == ENTRY
        assert not list(edit.folder.rglob("config.json"))
    finally:
        edit.close()


def test_refuse_changed_code_existing_destination_and_links(project, tmp_path):
    trial, host, work, live = project
    trial.load(host)
    path = work / "ui/__init__.py"
    write(path, ENTRY + "# changed\n")
    with pytest.raises(ValueError, match="源码已改变"):
        _confirm_install(trial)
    assert not live.exists()
    write(path, ENTRY)
    live.mkdir(parents=True)
    with pytest.raises(ValueError, match="同名"):
        _confirm_install(trial)
    (work / "redirect").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="链接"):
        trial.load(host)
    assert not trial.ready


def test_install_failure_restores_old_files(project, monkeypatch):
    trial, host, work, live = project
    trial.load(host)
    _confirm_install(trial)
    edit = UITrial(NAME)
    write(edit.work / NAME / "ui/__init__.py", ENTRY + "# trial\n")
    edit.load(host)
    service = PluginHostService.get_instance()
    monkeypatch.setattr(service, "reload_plugin_targeted", lambda *a, **k: {"ui": False})
    try:
        with pytest.raises(RuntimeError, match="注册失败"):
            _confirm_install(edit)
        assert (live / "ui/__init__.py").read_text() == ENTRY
    finally:
        edit.close()


@pytest.mark.parametrize("position", ["left", "right", "bottom", "full", "completion", "window"])
def test_live_choices_persist_only_after_install(project, fresh_registry, position):
    from pathlib import Path
    from runpy import run_path

    trial, parent, work, live = project
    scaffold = (
        Path(__file__).resolve().parents[2] / "plugins/system-skills/skills/ui-plugin-creator/scripts/scaffold_ui.py"
    )
    write(work / "ui/__init__.py", run_path(str(scaffold))["registration"](NAME, "云朵", position))
    write(
        work / "ui/page.py",
        """from PyQt5.QtWidgets import QLineEdit

class PluginPage(QLineEdit):
    def apply_studio_choice(self, value):
        self.setPlaceholderText(value)
""",
    )
    choice = work / "ui/studio-choice.json"
    initial = '{"question":"天空？","options":["暖阳","星夜"],"selected":"暖阳"}'
    write(choice, initial)
    card = trial.load(parent)
    assert trial.ready and trial.ready.placement == position and card.placeholderText() == "暖阳"
    card.setText("试用")
    confirm = trial._prepare_install(lambda: None)
    trial.choose(card, "星夜")
    with pytest.raises(ValueError, match="改变"):
        confirm(trial)
    assert card.placeholderText() == "星夜" and card.text() == "试用"
    assert choice.read_text() == initial and not live.exists()
    with pytest.raises(ValueError):
        trial.choose(card, "其他")
    assert trial.load(parent).placeholderText() == "星夜"
    write(choice, initial + " ")
    with pytest.raises(ValueError, match="源码已改变"):
        _confirm_install(trial)
    write(choice, initial)
    _confirm_install(trial)
    assert fresh_registry.is_loaded(NAME) and choice.read_text() == initial
    entry = fresh_registry.get_window_info(NAME) if position == "window" else fresh_registry.get_floating_cards()[NAME]
    opened = entry.widget_class(parent=parent)
    assert opened.placeholderText() == "星夜" and opened.text() == ""


@pytest.mark.parametrize(
    "raw",
    [
        "{}",
        "x" * 4097,
        '{"question":"？","options":["A","A"],"selected":"A"}',
        '{"question":"？","options":["A","B"],"selected":"C"}',
    ],
)
def test_invalid_choice_rejected_before_install(project, raw):
    trial, parent, work, live = project
    write(work / "ui/studio-choice.json", raw)
    with pytest.raises(ValueError, match="studio-choice.json"):
        trial.load(parent)
    assert not trial.ready and not live.exists()


def test_initial_receipt_is_not_a_submission_and_resume_preserves_response(project):
    import json

    trial, _, _, _ = project
    reply = trial.folder / "reply.json"
    assert json.loads(reply.read_bytes()) == {"id": 0, "ok": True, "status": "ready"}
    assert not (trial.folder / "result.json").exists()
    write(trial.work / "request.json", '{"id":1,"action":"progress","message":"画星星"}')
    trial.accept_request()
    trial.prepare()
    assert json.loads(reply.read_bytes()) == {"id": 1, "ok": True}


def test_legacy_recovery_is_read_only_until_trial_requested(project):
    from importlib import import_module

    track_class = import_module("plugins.plugin-hub.ui.preview").PreviewTrack
    trial, host, root, live = project
    (trial.work / "request.json").unlink()
    (trial.folder / "API.md").unlink()
    write(trial.folder / "progress.json", '{"base":"","id":"1","message":"正在设计标题"}')
    corrupt = UITrial()
    write(corrupt.folder / "record.json", "{")
    link = trial.folder.parent / ("f" * 32)
    link.symlink_to(trial.folder, target_is_directory=True)
    (session,) = UITrial.restore_all()
    track = track_class.resume(session)
    assert track.deferred and track.started and track.progress == "正在设计标题"
    assert not session.ready and not session.revisions and not live.exists()
    assert not (trial.folder / "record.json").exists() and not (trial.folder / "API.md").exists()
    session.prepare()
    assert session.load(host).isWidgetType()
    session.close()
    session.dismiss()
    assert UITrial.restore_all() == [] and root.is_dir()


def test_live_snapshots_do_not_replace_liked_versions_or_overwrite_user_changes(project):
    trial, host, work, live = project
    trial.load(host)
    trial.liked = 1
    original = trial.revisions[0]
    write(work / "ui/__init__.py", ENTRY + "# editing\n")
    trial.load(host, live=True)
    scratch = trial.ready.root
    assert trial.revisions == [original] and trial.matches_work()
    trial.close()
    assert not scratch.exists() and original.exists()
    trial.load(host, live=True)
    _confirm_install(trial)
    assert trial.installed and len(trial.revisions) == 2 and trial.liked == 1
    trial.remember({"brief": "测试更新"})
    trial.close()
    (restored,) = UITrial.restore_all()
    assert restored.installed and restored.liked == 1
    write(live / "ui/__init__.py", ENTRY + "# local update\n")
    try:
        restored.load(host, reuse_previous=True)
        assert len(restored.revisions) == 2
        with pytest.raises(ValueError, match="原插件已改变"):
            # 已安装版本不能再次进入确认流程；单独覆盖事务层的来源校验。
            from plugins.extension_host.services.studio import check_installed

            check_installed(restored.plugin, restored.baseline)
    finally:
        restored.close()


def test_fast_first_requires_complete_write_and_keeps_a_single_copy(project):
    import json

    _, parent, _, _ = project
    trial = UITrial()
    path = trial.work / "first.py"
    source = """# {"name":"tiny-tree","title":"小树","position":"right","hint":"点我"}
from PyQt5.QtWidgets import QPushButton

class PluginPage(QPushButton):
    def __init__(self,parent=None):
        super().__init__("树",parent)
"""
    write(path, source)
    trial.accept_request()
    assert not trial.plugin and not (trial.folder / "ready.json").exists()
    write(path, source + "# play\n")
    trial.accept_request()
    trial.accept_request()
    assert trial.load(parent).text() == "树"
    assert len(trial.revisions) == 1
    assert json.loads((trial.folder / "reply.json").read_bytes())["id"] == 1
    assert (trial.work / "tiny-tree/ui/page.py").read_text() == path.read_text()
    trial.close()


def test_restore_delete_and_erase_do_not_touch_live_plugin(project):
    import json

    trial, parent, _, live = project
    trial.load(parent)
    trial.remember({"brief": "测试小树", "alias": "树屋"})
    key = trial.folder.name
    trial.checkpoint(
        (
            trial.plugin,
            NAME,
            b'{"count":5,"password":1234,"note":"private","address":[1],"bubbles":[[8,12,4]],"names":["a"]}',
        )
    )
    restored_state = UITrial(_resume=key).take_play()
    assert restored_state and json.loads(restored_state[2]) == {"count": 5, "bubbles": [[8, 12, 4]]}
    _confirm_install(trial)
    trial.remember(trial.record)
    trial.close()
    original = (live / "ui/__init__.py").read_bytes()
    trial.trash()
    assert not trial.folder.exists() and not UITrial.restore_all()
    assert UITrial.deleted() == [{"id": key, "name": "树屋"}]
    with pytest.raises(ValueError):
        UITrial.recover("../plugins", erase=True)
    (trial.folder).mkdir()
    with pytest.raises(ValueError):
        UITrial.recover(key)
    trial.folder.rmdir()
    restored = UITrial.recover(key)
    assert restored is not None
    assert restored.installed and restored.record["alias"] == "树屋" and len(restored.revisions) == 1
    restored.trash()
    UITrial.recover(key, erase=True)
    assert UITrial.deleted() == [] and not restored.folder.exists()
    assert (live / "ui/__init__.py").read_bytes() == original


def test_create_web_list_in_studio(project, qtbot):
    import json

    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    _, parent, _, _ = project
    trial = UITrial()
    try:
        request = {
            "id": 1,
            "action": "create",
            "name": "sample-tasks",
            "title": "任务",
            "position": "right",
            "ui": "web-list",
        }
        write(trial.work / "request.json", json.dumps(request))
        trial.accept_request()
        assert json.loads((trial.folder / "reply.json").read_bytes())["ok"]
        parent.resize(350, 480)
        parent.show()
        page = trial.load(parent)
        qtbot.waitUntil(lambda: page._ready, timeout=10000)

        def has_button():
            results = []
            page.view.page().runJavaScript("!!document.querySelector('.list-item button')", results.append)
            qtbot.waitUntil(lambda: bool(results))
            return results[0]

        qtbot.waitUntil(has_button)
        page.run_js("document.querySelector('.list-item button').click()")
        qtbot.waitUntil(lambda: page._rows["0"]["done"])
        trial.mark_ready()
        assert trial.ready and not trial.installed
    finally:
        trial.close()


def test_trial_confirm_bound_to_authorization_and_revision(project):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.qt_frontend.capabilities.ui_core import _plugin_trial

    trial, host, _, live = project
    check = Mock()
    ctx = SimpleNamespace(plugin="plugin-hub", check_access=check)
    factory = _plugin_trial(host, ctx)
    with pytest.raises(ValueError):
        factory(review=trial)
    trial.load(host)
    with pytest.raises(ValueError):
        factory(review=trial, restore=True)
    confirm = factory(review=trial)
    assert not hasattr(trial, "install")
    trial.ready.capabilities.append("storage.data_dir")
    with pytest.raises(ValueError, match="改变"):
        confirm(trial)
    trial.ready.capabilities.pop()
    with pytest.raises(ValueError, match="重新确认"):
        confirm(trial)
    confirm = factory(review=trial)
    trial.load(host)
    with pytest.raises(ValueError, match="改变"):
        confirm(trial)
    confirm = factory(review=trial)
    check.side_effect = PermissionError("撤回")
    with pytest.raises(PermissionError, match="撤回"):
        confirm(trial)
    ctx.plugin = "studio-scratchpad"
    with pytest.raises(PermissionError, match="只有插件扩展"):
        factory(review=trial)
    assert not live.exists()


def test_native_trial_review_and_entry_rpc(project, monkeypatch, qtbot, fresh_registry):
    from importlib import import_module
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.qt_frontend.capabilities.ui_core import _plugin_trial

    web = import_module("plugins.plugin-hub.ui.page")
    trial, host, _, live = project
    check = Mock()
    factory = _plugin_trial(host, SimpleNamespace(plugin="plugin-hub", check_access=check))
    item = {
        "name": "local-layout",
        "enabled": True,
        "layout_commands": ["show"],
        "direct_ui": True,
        "places": [{"kind": "command", "key": "show"}],
    }
    activate = Mock(return_value=True)
    api = {"catalog": lambda: {"plugins": [item]}, "grouped": lambda: {}, "activate": activate}
    caps = {"plugin.entries": lambda: api, "plugin.trial": factory}
    monkeypatch.setattr(web, "caps_for", lambda name, **_: caps.get(name))
    monkeypatch.setattr(web.PluginHubPage, "_create_view", lambda self: None)
    monkeypatch.setattr(web.PluginHubPage, "load", lambda self: None)
    monkeypatch.setattr(web.PluginHubPage, "_subscribe_events", lambda self: None)
    page = web.PluginHubPage()
    qtbot.addWidget(page)
    monkeypatch.setattr(page, "rpc_close", lambda: {"ok": True})
    assert page.rpc_entries()["entries"][0]["key"] == "show"
    assert not page.rpc_activate("show", "layout", "other")["ok"]
    assert not page.rpc_activate("old", "layout", "local-layout")["ok"]
    item["blocked"] = True
    assert not page.rpc_activate("show", "layout", "local-layout")["ok"]
    activate.assert_not_called()
    item["blocked"] = False
    assert page.rpc_activate("show", "layout", "local-layout")["ok"]
    activate.assert_called_once_with("layout", "show")

    panel = page.trial
    page._track = web.PreviewTrack(trial)
    panel.load(page._track)
    assert panel.widget and not panel.error, panel.error
    panel.install.click()
    assert panel.reviewing and not live.exists()
    panel.edit.click()
    assert not panel.reviewing and not live.exists()
    panel.install.click()
    check.side_effect = PermissionError("撤回")
    panel.install.click()
    assert "撤回" in panel.notice.text() and not live.exists()
    check.side_effect = None
    panel.install.click()
    assert not live.exists()
    panel.install.click()
    assert live.is_dir() and trial.installed and fresh_registry.is_loaded(NAME)
    panel.reset()


def test_trial_real_pool_unregistration_cancels_pending_install(project):
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.qt_frontend.capabilities.ui_core import _plugin_trial

    trial, host, _, live = project
    trial.load(host)
    registry = CapabilityRegistry()
    try:
        registry.register("plugin.trial", _plugin_trial, surface="ui", owner="qt_frontend")
        pool = registry.build_pool(host=host, surface="ui", plugin="plugin-hub", declared={"plugin.trial"})
        confirm = pool["plugin.trial"](review=trial)
        registry.unregister("plugin.trial", surface="ui")
        with pytest.raises(PermissionError):
            confirm(trial)
        assert not live.exists()
    finally:
        registry.clear()


def test_trial_rechecks_reviewed_access_and_work_location(project, tmp_path):
    trial, host, work, live = project
    trial.load(host)
    trial.ready.capabilities.clear()
    with pytest.raises(ValueError, match="声明已改变"):
        _confirm_install(trial)
    assert not live.exists()
    trial.load(host)
    confirm = trial._prepare_install(lambda: None)
    moved = tmp_path / "relocated"
    trial.work.rename(moved)
    trial.work.symlink_to(moved, target_is_directory=True)
    with pytest.raises(ValueError, match="链接"):
        confirm(trial)
    assert not live.exists()
    with pytest.raises(ValueError, match="重新确认"):
        confirm(trial)


def test_host_checks_single_source_and_version_before_mount(project):
    from plugins.qt_frontend.dependencies import ui_sources

    trial, host, work, live = project
    project_id = trial.folder.name
    preview = ui_sources.preview_source_v1(project_id, "")
    assert preview["name"] == NAME
    with pytest.raises(ValueError, match="目标插件名"):
        ui_sources.preview_source_v1(project_id, "another")
    trial.load(host)
    ready = trial.ready
    assert ready.files == preview["files"] and trial.matches_work()
    write(ready.root / "ui/__init__.py", ENTRY + "# changed")
    with pytest.raises(ValueError, match="快照被改动"):
        ui_sources.check_snapshot_v1(project_id, NAME, ready.root.parent.name, ready.files)
    (work.parent / "other").mkdir()
    assert not trial.matches_work()
    with pytest.raises(ValueError, match="找到 2 个"):
        trial.load(host)
    assert not live.exists()


def test_host_request_receipts_ignore_replay_and_refuse_install(project):
    import json

    trial, _, _, live = project
    request = trial.work / "request.json"
    reply = trial.folder / "reply.json"
    write(request, '{"id": 2, "action": "stage", "entry": "one"}')
    trial.accept_request()
    assert json.loads(reply.read_bytes())["revision"] == "2"
    write(request, '{"id": 2, "action": "stage", "entry": "two"}')
    trial.accept_request()
    assert json.loads((trial.folder / "ready.json").read_bytes())["entry"] == "one"
    write(request, '{"id": 3, "action": "install"}')
    trial.accept_request()
    assert json.loads(reply.read_bytes())["ok"] is False
    assert not live.exists()
