# -*- coding: utf-8 -*-
"""test_assistant_card.py — 单列主页面冒烟测试。"""

import importlib.util
import os
import sys
import threading
import time
import types
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt5.QtWidgets")

from PyQt5.QtWidgets import QApplication  # noqa: E402

_APP = QApplication.instance() or QApplication([])

_ROOT = Path(__file__).resolve().parents[3]
_UI_DIR = _ROOT / "plugins" / "assistant_hub" / "ui"

_pkg_name = "ui_plugin_assistant_hub"
if _pkg_name not in sys.modules:
    pkg = types.ModuleType(_pkg_name)
    pkg.__path__ = [str(_UI_DIR)]
    sys.modules[_pkg_name] = pkg

if "assistant_hub_manager" not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        "assistant_hub_manager", str(_ROOT / "plugins" / "assistant_hub" / "assistant_manager.py")
    )
    _mgr_mod = importlib.util.module_from_spec(_spec)
    sys.modules["assistant_hub_manager"] = _mgr_mod
    _spec.loader.exec_module(_mgr_mod)


def _load(name: str, file: str):
    full = f"{_pkg_name}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, str(_UI_DIR / file))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


for _f in ("assistant_avatar", "arc_stack", "overlays", "sections", "rename_dialog"):
    _load(_f, f"{_f}.py")
card_mod = _load("assistant_card", "assistant_card.py")


def test_personas_reuse_and_retire_before_deferred_delete(qtbot, tmp_path):
    avatar = tmp_path / "avatar.png"
    items = [{"id": "test", "name": "测试", "avatar_path": str(avatar)}]
    section = card_mod.AboutSection(items, "test")
    qtbot.addWidget(section)
    section.show()
    original = section._chips[0]
    section.rebuild_chips([dict(items[0])])
    assert section._chips[0] is original
    assert original._selected

    items[0]["name"] = "更新"
    section.rebuild_chips(items)
    updated = section._chips[0]
    assert original.isHidden() and updated is not original
    assert updated._selected and updated._name.text() == "更新"
    avatar.touch()
    section.rebuild_chips(items)
    assert updated.isHidden()
    assert section._chips_row.count() == 2  # 人格及新增按钮
    with qtbot.waitSignal(section.personaChangeRequested) as signal:
        section._chips[0].clicked.emit()
    assert signal.args == ["test"]


def test_card_construct_and_bind(tmp_path, monkeypatch):
    """构造主页面：创建助手 → 绑定编辑器 → 切换助手。"""
    mgr_mod = sys.modules["assistant_hub_manager"]
    mgr_mod.AssistantManager.reset_instance()
    mgr = mgr_mod.AssistantManager.get_instance(root_dir=str(tmp_path / "hub"))
    a = mgr.create("小狐")

    card = card_mod.AssistantCardWidget()
    # 空库自动 seed 4 个预设助手（build/hanako/pure/viper）+ 测试新建 1 个
    assert len(card._stack._cards) == 5
    # 默认绑定主助手 build（seed 时 build 设为主助手，排序居首，显示名 DriFox）
    assert card._active_aid == "build"
    assert card._name_label.text() == "DriFox"

    refreshed = []
    monkeypatch.setattr(card, "_refresh_memory", refreshed.append)
    # 新建第二个 → 切换
    b = mgr.create("二号")
    card._reload_all(select_aid=b.id)
    assert card._active_aid == b.id
    assert card._name_label.text() == "二号"

    # 删除：删 a 后当前助手不变（仍绑 b）
    mgr.delete(a.id)
    card._reload_all(select_aid=b.id)
    assert card._active_aid == b.id
    assert mgr.has(b.id)
    _APP.processEvents()
    assert refreshed == [b.id]


def test_narrow_assistant_profile_keeps_actions_in_view(tmp_path, monkeypatch, qtbot):
    from PyQt5.QtCore import QPoint, Qt

    manager_type = card_mod.AssistantManager
    monkeypatch.setattr(manager_type, "_instance", None)
    mgr = manager_type.get_instance(root_dir=str(tmp_path / "hub"))
    name = "项目文件和数据分析助手" * 6
    mgr.create(name)
    card = card_mod.AssistantCardWidget()
    qtbot.addWidget(card)
    card.resize(520, 610)
    card.show()
    qtbot.waitUntil(lambda: card._pending_bind is None)
    target = next(item for item in card._stack._cards if item.name == name)
    qtbot.mouseClick(target, Qt.LeftButton)
    qtbot.waitUntil(lambda: card._profile._name.text() == name)
    assert card._name_label.toolTip() == name
    assert card._name_label.text().endswith("…")
    for action in (card._set_primary_btn, card._delete_btn, card._profile._name, card._profile._addressing):
        assert action.isVisible()
        assert action.mapTo(card, QPoint(action.width(), 0)).x() <= card.width()
        assert action.visibleRegion().contains(action.rect().center())


def test_profile_saved_before_switch_and_close(tmp_path, monkeypatch, qtbot):
    from PyQt5.QtCore import Qt

    manager_type = card_mod.AssistantManager
    monkeypatch.setattr(manager_type, "_instance", None)
    mgr = manager_type.get_instance(root_dir=str(tmp_path / "hub"))
    card = card_mod.AssistantCardWidget()
    qtbot.addWidget(card)
    card.resize(770, 630)
    card.show()
    qtbot.waitUntil(lambda: card._pending_bind is None)
    first, second = card._stack._cards[:2]
    original = second.name
    for field, text in ((card._profile._name, "Fox"), (card._profile._addressing, "Sam")):
        field.selectAll()
        qtbot.keyClicks(field, text)
    qtbot.mouseClick(second, Qt.LeftButton)
    qtbot.waitUntil(lambda: card._pending_bind is None)
    assert mgr.get(first.aid).name == first.name == "Fox"
    assert mgr.get(first.aid).user_addressing == "Sam"
    assert card._profile._name.text() == original
    assert not card._profile._debounce.isActive()
    card._profile._name.selectAll()
    qtbot.keyClicks(card._profile._name, "Fox2")
    card.hide()
    assert mgr.get(second.aid).name == second.name == "Fox2"
    assert not card._profile._debounce.isActive()


def test_cards_only_activate_on_left_click(tmp_path, monkeypatch, qtbot):
    from PyQt5.QtCore import Qt

    manager_type = card_mod.AssistantManager
    monkeypatch.setattr(manager_type, "_instance", None)
    mgr = manager_type.get_instance(root_dir=str(tmp_path / "hub"))
    card = card_mod.AssistantCardWidget()
    qtbot.addWidget(card)
    card.show()
    qtbot.waitUntil(lambda: card._pending_bind is None)
    assistant = mgr.get(card._active_aid)
    original = assistant.yuan, assistant.tool_access
    persona = next(chip for chip in card._about._chips if not chip._selected)
    tools = card._tool_access._chips["none"]
    for target in (card._stack._cards[1], persona, tools):
        qtbot.mouseClick(target, Qt.RightButton)
    assert card._active_aid == assistant.id
    assert (assistant.yuan, assistant.tool_access) == original
    qtbot.mouseClick(persona, Qt.LeftButton)
    assert assistant.yuan != original[0]
    qtbot.mouseClick(tools, Qt.LeftButton)
    assert assistant.tool_access == "none" and tools._selected


def test_card_persona_change(tmp_path):
    mgr_mod = sys.modules["assistant_hub_manager"]
    mgr_mod.AssistantManager.reset_instance()
    mgr = mgr_mod.AssistantManager.get_instance(root_dir=str(tmp_path / "hub2"))
    a = mgr.create("人格测试")
    card = card_mod.AssistantCardWidget()
    card._active_aid = a.id
    card._on_persona_change("hanako")
    assert mgr.get(a.id).yuan == "hanako"
    card._on_persona_change("none")
    assert mgr.get(a.id).yuan == "none"


def test_main_thread_call_dispatches_from_daemon_thread(tmp_path):
    """后台线程投递的 UI 回调必须真的落到主线程执行。

    QTimer.singleShot(0, fn) 在纯 Python daemon 线程里**永不触发** —— Qt 在
    调用方线程创建 QSingleShotTimer，而该线程没有 Qt 事件循环。后果：
    _dream_done() 不执行 → _dream_running 恒为 True → UI 卡在"Dream 整理中…"，
    且之后每次点击 Dream 都被 `_on_dream_run` 开头的 `_dream_running` 守卫吞掉。
    """
    mgr_mod = sys.modules["assistant_hub_manager"]
    mgr_mod.AssistantManager.reset_instance()
    mgr_mod.AssistantManager.get_instance(root_dir=str(tmp_path / "hub3"))
    card = card_mod.AssistantCardWidget()

    seen = {}
    main_tid = threading.get_ident()

    def _cb():
        seen["tid"] = threading.get_ident()

    t = threading.Thread(target=lambda: card._main_thread_call.emit(_cb), daemon=True)
    t.start()
    t.join()

    deadline = time.time() + 5
    while "tid" not in seen and time.time() < deadline:
        _APP.processEvents()
        time.sleep(0.01)

    assert seen.get("tid") == main_tid, "后台线程投递的回调未在主线程执行（UI 会永久卡住）"


def test_main_thread_call_swallows_callback_exception(tmp_path):
    """回调抛异常不能外溢到 Qt 事件循环（否则会打断主线程）。"""
    mgr_mod = sys.modules["assistant_hub_manager"]
    mgr_mod.AssistantManager.reset_instance()
    mgr_mod.AssistantManager.get_instance(root_dir=str(tmp_path / "hub4"))
    card = card_mod.AssistantCardWidget()
    # 直接调用槽函数（同步），异常应被吞掉
    card._run_on_main_thread(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    card._run_on_main_thread(None)  # 非 callable 也不炸


def test_worker_threads_do_not_use_single_shot():
    """守护：后台线程路径不得再出现 QTimer.singleShot（它不会触发）。

    文件里仅允许 1 处 —— `_reload_all` 的 `_do_bind`（主线程，用于延后一帧布局）。
    任何后台线程（Dream / 经验反思）里的 UI 回调都必须走 `_main_thread_call.emit()`。
    """
    import ast

    src = (_UI_DIR / "assistant_card.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    # 只统计真实调用节点（注释/文档里提到 QTimer.singleShot 不算）
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "singleShot"
    ]
    assert len(calls) == 1, (
        f"assistant_card.py 有 {len(calls)} 处 QTimer.singleShot 调用（应只有 1 处主线程用法）；"
        "后台线程里 QTimer.singleShot 永不触发，请改用 self._main_thread_call.emit(...)"
    )


def test_search_memory_in_card(tmp_path, monkeypatch, qtbot):
    from PyQt5.QtWidgets import QWidget

    manager_type = card_mod.AssistantManager
    monkeypatch.setattr(manager_type, "_instance", None)
    mgr = manager_type.get_instance(root_dir=str(tmp_path / "hub"))
    aid = mgr.active_id()
    wd = str(tmp_path / "project")
    mgr.append_memory_entry(aid, "工具与环境", "光标锁定需核对原生事件")
    mgr.write_project_memory(aid, wd, "## 视口\n- 光标锁定沿用既有视口坐标")
    mgr.append_daily(aid, wd, "光标锁定已完成离屏验证", "2024-06-11", summary="回归")
    mgr.mark_daily_distilled(aid, wd, "2024-06-11")
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(900, 650)
    monkeypatch.setattr(card_mod, "_host_window", lambda: host)
    monkeypatch.setattr(mgr, "_current_workdir", lambda *args: wd)
    captured = []
    monkeypatch.setattr(card_mod, "_open_dialog", captured.append)
    card = card_mod.AssistantCardWidget()
    qtbot.addWidget(card)
    card._memory._search_btn.click()
    dialog = captured.pop()
    dialog._query.setText("光标锁定")
    dialog._query.returnPressed.emit()
    qtbot.waitUntil(lambda: dialog._results.count() == 3)
    details = []
    for i in range(3):
        dialog._results.setCurrentRow(i)
        details.append(dialog._detail.toPlainText())
    assert any("全局记忆" in d and "原生事件" in d for d in details)
    assert any("项目记忆" in d and "视口坐标" in d for d in details)
    assert any("执行日志" in d and "已归档" in d and "离屏验证" in d for d in details)
    dialog._query.setText("木星轨道")
    dialog._submit.click()
    qtbot.waitUntil(lambda: dialog._submit.isEnabled())
    assert "没有找到" in dialog._hint.text()
    assert dialog._results.count() == 0 and not dialog._detail.toPlainText()
    wd = ""
    card._memory._search_btn.click()
    dialog = captured.pop()
    assert "仅搜索全局记忆" in dialog._hint.text()
    dialog._query.setText("光标锁定")
    dialog._submit.click()
    qtbot.waitUntil(lambda: dialog._results.count() == 1)
    assert "全局记忆" in dialog._detail.toPlainText()


def test_memory_graph_navigation_edit_and_review(tmp_path, monkeypatch, qtbot):
    from PyQt5.QtWidgets import QWidget
    from ui_plugin_assistant_hub.memory_graph import MemoryGraphDialog

    manager_type = card_mod.AssistantManager
    monkeypatch.setattr(manager_type, "_instance", None)
    mgr = manager_type.get_instance(root_dir=str(tmp_path / "hub"))
    aid = mgr.active_id()
    wd = str(tmp_path / "project")
    mgr.write_project_memory(aid, wd, "银杏路由=R-6240\n重新装载配置")
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(920, 660)
    dialog = MemoryGraphDialog(mgr, aid, wd, host)
    dialog.items.setCurrentRow(1)
    dialog.edit_node.click()
    dialog.edits["name"].setText("重载服务")
    dialog.save.click()
    dialog.items.setCurrentRow(0)
    dialog.edit_node.click()
    dialog.edits["name"].setText("银杏路由")
    dialog.edits["aliases"].setText("转运通道")
    dialog.edits["fix"].setText("重载服务")
    dialog.save.click()
    assert dialog.pages.currentIndex() == 0
    assert dialog.canvas.links == [("修复", "重载服务", 1, False)]
    dialog._navigate(1)
    assert dialog.canvas.links == [("修复", "银杏路由", 0, True)]
    dialog._navigate(0)
    dialog.filter.setText("转运通道")
    assert dialog.items.isRowHidden(1) and not dialog.items.isRowHidden(0)
    dialog.filter.setText("重载服务")
    assert dialog.items.currentRow() == 1
    dialog.filter.setText("天王星")
    assert dialog.items.currentRow() == -1 and not dialog.edit_body.isEnabled()
    dialog.filter.clear()
    dialog.edit_body.click()
    dialog.content.setPlainText("银杏路由=R-2540")
    dialog.correct.click()
    assert "R-2540" in mgr.recall_memory(aid, wd, "转运通道", session_id="graph")
    mgr.finish_memory_turn(aid, wd, "graph", "R-2540")
    dialog._refresh()
    dialog.tab_buttons[1].click()
    assert dialog.tabs.currentIndex() == 1
    dialog.events.setCurrentRow(next(i for i, e in enumerate(dialog.info["events"]) if e["status"] == "observed"))
    dialog.ratings["verified"].click()
    assert dialog.metrics[1].text() == "1"
    assert not dialog.widget.grab().isNull()
    dialog.tab_buttons[0].click()
    dialog.edit_node.click()
    dialog.unbind.click()
    assert not mgr.recall_memory(aid, wd, "转运通道")


def test_graph_evidence_never_edits_wrong_row(qtbot, tmp_path, monkeypatch):
    from PyQt5.QtWidgets import QWidget
    from ui_plugin_assistant_hub.memory_graph import MemoryGraphDialog

    manager_type = card_mod.AssistantManager
    monkeypatch.setattr(manager_type, "_instance", None)
    mgr = manager_type.get_instance(root_dir=str(tmp_path / "hub"))
    aid = mgr.active_id()
    wd = str(tmp_path / "wd")
    mgr.write_project_memory(aid, wd, "检查任务队列")
    mgr.append_daily(aid, wd, "复测成功", "2025-03-01")
    mgr.bind_memory_concept(
        aid,
        wd,
        "project",
        "L1",
        mgr.memory_fingerprint(aid, "project", wd),
        dict(kind="decision", name="队列", evidence=["2025-03-01#1"]),
    )
    host = QWidget()
    qtbot.addWidget(host)
    dlg = MemoryGraphDialog(mgr, aid, wd, host)
    dlg._navigate(dlg.canvas.links[0][2])
    assert dlg.body.toPlainText() == "复测成功"
    assert not dlg.edit_body.isEnabled() and not dlg.edit_node.isEnabled()
    dlg._navigate(-1)
    assert dlg.body.toPlainText() == "检查任务队列" and dlg.edit_body.isEnabled()
    dlg.edit_node.click()
    dlg.edits["name"].setText("新名字")
    mgr.bind_memory_concept(
        aid, wd, "project", "L1", mgr.memory_fingerprint(aid, "project", wd), dict(kind="decision", name="另一窗口")
    )
    dlg.save.click()
    assert "本体已更新" in dlg.hint.text()
    assert "另一窗口" in mgr.memory_ontology(aid, wd)
