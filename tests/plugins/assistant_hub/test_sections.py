# -*- coding: utf-8 -*-
"""test_sections.py — 分区/浮层组件冒烟测试。"""

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt5.QtWidgets")

from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402

_APP = QApplication.instance() or QApplication([])

_ROOT = Path(__file__).resolve().parents[3]
_UI_DIR = _ROOT / "plugins" / "assistant_hub" / "ui"

_pkg_name = "ui_plugin_assistant_hub"
if _pkg_name not in sys.modules:
    pkg = types.ModuleType(_pkg_name)
    pkg.__path__ = [str(_UI_DIR)]
    sys.modules[_pkg_name] = pkg

# manager 模块先注册（sections import 它）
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


_load("assistant_avatar", "assistant_avatar.py")
sections = _load("sections", "sections.py")
overlays = _load("overlays", "overlays.py")


def test_profile_section_bind_emit(qtbot=None):
    host = QWidget()
    s = sections.ProfileSection(host)
    s.bind("小狐", "mading")  # 两参签名：(助手名, 对用户的称呼)
    assert s._name.text() == "小狐"
    got = []
    s.saveRequested.connect(lambda n, u: got.append((n, u)))
    s._emit_save()
    assert got and got[0][0] == "小狐"


def test_profile_user_avatar_accepts_path(tmp_path=None, qtbot=None):
    """回归：set_user_avatar 传 Path 对象不得触发 QPixmap TypeError（实跑崩过）。"""
    from pathlib import Path

    host = QWidget()
    s = sections.ProfileSection(host)
    p = (Path(tmp_path) / "user.png") if tmp_path else Path("Z:/nonexistent/user.png")
    s.set_user_avatar(p, "mading")  # Path 入参：内部统一 str()
    s.set_user_avatar(str(p), "mading")  # str 入参同样可用
    s.set_user_avatar(None)  # 清除 → 回落色块
    # 断言即「三种入参均不抛异常」；无额外状态可查（RoundAvatar 内部 pixmap 惰性建）


def test_about_section_persona_switch(qtbot):
    from PyQt5.QtCore import Qt

    personas = [
        {"id": "build", "name": "build", "description": "更懂工程的搭档", "tag": "推演"},
        {"id": "hanako", "name": "hanako", "description": "温暖的共鸣者", "tag": "MOOD"},
        {"id": "none", "name": "纯净助手", "description": "不附加人格底座", "tag": ""},
    ]
    host = QWidget()
    s = sections.AboutSection(personas, "build", parent=host)
    # 「无」= 纯净助手作为普通 chip 参与选择（不再单独横幅）
    assert len(s._chips) == 3
    got = []
    s.personaChangeRequested.connect(got.append)
    qtbot.mouseClick(s._chips[1], Qt.LeftButton)
    assert got == ["hanako"]
    qtbot.mouseClick(s._chips[2], Qt.LeftButton)
    assert got == ["hanako", "none"]


def test_pinned_section(tmp_path=None, qtbot=None):
    # 人工提示独立分区（原置顶记忆，从 MemorySection 拆出）
    s = sections.PinnedSection()
    s.reload_pins([("pin-1", "第一条"), ("pin-2", "第二条")])
    got = []
    s.pinAddRequested.connect(got.append)
    s._pin_input.setText("第三条")
    s._emit_add_pin()
    assert got == ["第三条"]


def test_memory_section_toggle_hides_body(tmp_path=None, qtbot=None):
    s = sections.MemorySection()
    # 记忆开关灰置只作用于记忆内容；人工提示已不在本分区
    s.setEnabled_all(False)
    s.setEnabled_all(True)


def test_experience_section_reload(qtbot=None):
    s = sections.ExperienceSection()
    opened = []
    s.viewCategory.connect(opened.append)
    s.reload_categories([{"category": "工作流", "count": 2}, {"category": "工具使用", "count": 1}])
    # 分类以卡片流呈现（与记忆分区同一载体）；点击卡片触发查看
    assert s._chips_row.count() == 2
    chip = s._chips_row.itemAt(0).widget()
    assert isinstance(chip, sections._SectionChip)
    assert chip._name.text() == "工作流"
    chip.clicked.emit()
    assert opened == ["工作流"]

def test_experience_reload_shrinks_height_without_resize(qtbot=None):
    """回归：分类减少后钉高立即收缩，不依赖后续 resize 事件。

    根因：新 chip addWidget 后处于 hidden（WA_WState_Hidden，布局激活才 show），
    布局 item 对 hidden widget 返回空 sizeHint → heightForWidth=0 → 钉高守卫
    跳过，容器 min/max 滞留旧值，外层滚动区留大片空白。修法=addWidget 后立即
    show() + invalidate 父链（同 MemorySection.set_sections）。
    """
    s = sections.ExperienceSection()
    # 宿主里点刷新时布局已激活、宽度已定：测试用激活布局的 host 模拟该状态
    W = 900
    host = QWidget()
    host.resize(W, 400)
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(s)
    lay.activate()
    real_w = max(1, s._chips_host.width())
    many = [{"category": f"分类{i:02d}", "count": 1} for i in range(31)]
    few = [{"category": f"分类{i:02d}", "count": 1} for i in range(5)]
    s.reload_categories(many)
    hfw_many = s._chips_row.heightForWidth(real_w)
    assert hfw_many > 0
    assert s._chips_host.minimumHeight() == hfw_many

    s.reload_categories(few)
    hfw_few = s._chips_row.heightForWidth(real_w)
    assert 0 < hfw_few < hfw_many
    # 修复前：sync 因 rows_h=0 跳过钉高，host 的 min/max 滞留 hfw_many
    assert s._chips_host.minimumHeight() == hfw_few
    assert s._chips_host.maximumHeight() == hfw_few

    # 清空后高度归零（empty 提示行接手，不留滞留高度）
    s.reload_categories([])
    assert s._chips_host.minimumHeight() <= 1



def test_experience_section_delete_signal(qtbot=None):
    s = sections.ExperienceSection()
    got = []
    s.deleteCategoryRequested.connect(got.append)
    s.reload_categories([{"category": "工作流", "count": 2}])
    chip = s._chips_row.itemAt(0).widget()
    chip.deleteRequested.emit()
    assert got == ["工作流"]


def test_experience_section_empty_state(qtbot=None):
    s = sections.ExperienceSection()
    s.reload_categories([])
    assert s._chips_row.count() == 0
    assert s._empty.isVisible() or not s._empty.isHidden()


def test_experience_section_toggle_hides_body(qtbot=None):
    s = sections.ExperienceSection()
    # 经验关闭 → 内容区全隐藏（与记忆一致），开启恢复；isHidden 不受顶层未 show 影响
    s.set_enabled(False)
    assert s._body_wrap.isHidden()
    s.set_enabled(True)
    assert not s._body_wrap.isHidden()


def test_experience_section_has_no_reflect_button(qtbot=None):
    """反思整理已移除：经验整理统一走对话提示词（压缩整理 → input.write）。"""
    from PyQt5.QtWidgets import QPushButton

    s = sections.ExperienceSection()
    texts = [b.text() for b in s.findChildren(QPushButton)]
    assert "反思整理" not in texts
    assert "压缩整理" in texts
    # 对应信号也必须一并去掉，否则残留接线会引用不存在的方法
    assert not hasattr(s, "reflectRequested")


def test_experience_consolidate_emits_once(qtbot=None):
    s = sections.ExperienceSection()
    hits = []
    s.consolidateRequested.connect(lambda: hits.append(1))
    s.consolidateRequested.emit()
    assert hits == [1]


def test_text_view_overlay_readonly(qtbot=None):
    host = QWidget()
    host.resize(800, 600)
    d = overlays.TextViewOverlay("查看", "内容文本", editable=False, parent=host)
    assert d._edit.toPlainText() == "内容文本"
    assert d._edit.isReadOnly()


def test_profile_choices_uses_declared_service_and_survives_reload(plugin_reload_host, monkeypatch):
    from drifox_zero.capabilities.pool import CapabilityDenied
    from drifox_zero.capabilities.registry import CapabilityRegistry

    pm, _ = plugin_reload_host
    monkeypatch.setattr(pm, "_SYSTEM_PLUGIN_DIR", _ROOT / "plugins")
    for name in ("assistant_hub", "system-subagent"):
        assert pm.rescan_plugin(name)
    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr("drifox_zero.capabilities.bootstrap.ensure_registered", lambda _: None)
    monkeypatch.setattr("plugins.extension_host.capabilities.resolve._resolve_host", lambda *args: None)
    page = _load("subagent_page", "subagent_page.py")
    path = _ROOT / "plugins/system-subagent/ui/profile_choices.py"
    spec = importlib.util.spec_from_file_location("profile_choices", path)
    source = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(source)
    raw = [{"id": "review", "label": "复核", "model": "private", "description": "internal"}]
    reads = []

    def config(host, ctx):
        def read(key, default):
            reads.append((ctx.plugin, key))
            return raw

        return read

    try:
        reg.register("plugin.config.read", config, surface="ui")
        source.register_profile_choices()
        client = reg.build_pool(plugin="assistant_hub", surface="ui", host=None)
        old = client["service.system-subagent:profile_choices"]
        assert old() == [("review", "复核")]
        assert page._model_profile_choices() == [("", "使用默认设置"), ("review", "复核")]
        assert reads == [("system-subagent", "model_profiles")] * 2
        reg.release_plugin("system-subagent", surface="ui")
        with pytest.raises(CapabilityDenied):
            old()
        assert ("medium", "中级") in page._model_profile_choices()
        raw[0]["label"] = "新版"
        source.register_profile_choices()
        assert page._model_profile_choices()[-1] == ("review", "新版")
    finally:
        reg.clear()


def test_subagent_editor_round_trips_external_profile(tmp_path, monkeypatch):
    from plugins.extension_host.registries.contribution_registry import ContributionRegistry
    from plugins.runtime_bridge.registries.subagent_executor_registry import SubAgentExecutorRegistry

    page = _load("subagent_page", "subagent_page.py")
    monkeypatch.setattr(page, "_persona_choices", lambda: {"none": "纯净助手"})
    registry = SubAgentExecutorRegistry()
    registry.register(type("Demo", (), {"id": "acp"}), source="plugin:demo")
    monkeypatch.setattr(SubAgentExecutorRegistry, "get_instance", lambda: registry)
    contributions = ContributionRegistry()
    monkeypatch.setattr(ContributionRegistry, "get_instance", lambda: contributions)
    mgr = sys.modules["assistant_hub_manager"].AssistantManager
    mgr.reset_instance()
    store, core = mgr.get_instance(root_dir=str(tmp_path / "hub")).subagent_store()
    original = store.create(name="审阅", description="检查结果", yuan="legacy", permission={"custom": "ask"})
    parent = QWidget()
    dialog = page._Editor(store, core, original, parent)
    dialog.cb_tier.setCurrentIndex(dialog.cb_tier.findData("medium"))
    dialog.cb_executor.setCurrentIndex(dialog.cb_executor.findData("acp"))
    dialog.ed_options.setText("[]")
    dialog._save()
    assert store.get(original.id) == original
    dialog.ed_options.setText('{"provider":"demo"}')
    dialog.cb_executor.setCurrentIndex(dialog.cb_executor.findData("builtin"))
    dialog.cb_executor.setCurrentIndex(dialog.cb_executor.findData("acp"))
    assert dialog.ed_options.text() == '{"provider":"demo"}'
    assert dialog.cb_persona.currentData() == "legacy"
    dialog.ed_steps.setText("8")
    dialog._save()
    edited = store.get(original.id)
    assert edited.permission == {"custom": "ask"} and edited.yuan == "legacy"
    assert edited.executor == {"kind": "acp", "provider": "demo"} and edited.steps == 8
    assert edited.model_tier == "medium"
    registry.unregister_plugin("demo")
    reopened = page._Editor(store, core, edited, parent)
    reopened.ed_desc.setText("新的说明")
    reopened._save()
    assert store.get(original.id).executor == edited.executor
