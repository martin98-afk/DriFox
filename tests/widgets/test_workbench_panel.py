# -*- coding: utf-8 -*-
"""WorkbenchPanel（右侧工作台）回归测试 — 零保留槽位 / 插件页模型

★ 面板对页面**零语义**：不内置任何页实现、不保留 page_id 槽位，全部页由插件
通过 ``register_workbench_tab`` 注册，顺序 = ``(metadata["order_hint"], 注册序)``，
默认落点 = ``metadata["default_landing"]`` 标记页。页签一律按 tab_id 定位。

覆盖：插件页 mount/unmount、order_hint 排序、默认落点、
tab_id 定位、通用 ``refresh_data()`` 协议、卡片页签追加、主题刷新、宽度边界、
WA_NativeWindow 穿透根治、空态页。纯离屏（offscreen）运行。

历史页实现见 ``plugins/history-manager``，
其自身行为由各自插件测试覆盖；本文件只验证面板的通用装配语义。
"""

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, ".")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QFrame, QLabel, QWidget  # noqa: E402

from app.widgets.workbench_panel import (  # noqa: E402
    PANEL_WIDTH_DEFAULT,
    PANEL_WIDTH_MAX,
    PANEL_WIDTH_MIN,
    WorkbenchPanel,
)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


class _DummyPage(QWidget):
    """最小插件页替身：带面板可选协议（refresh_style / refresh_data）"""

    def __init__(self, parent=None, context=None):
        super().__init__(parent)
        self._context = context or {}
        self.style_calls = 0
        self.data_calls = 0

    def refresh_style(self) -> None:
        self.style_calls += 1

    def refresh_data(self) -> None:
        self.data_calls += 1


class _NoProtocolPage(QWidget):
    """无 refresh_style / refresh_data 的裸页（面板不得因缺失协议报错）"""

    def __init__(self, parent=None, context=None):
        super().__init__(parent)
        self._context = context or {}


def _info(page_id: str, label: str, widget_class=_DummyPage, order_hint: int = 0, default: bool = False):
    meta = {"order_hint": order_hint}
    if default:
        meta["default_landing"] = True
    return SimpleNamespace(
        page_id=page_id,
        label=label,
        widget_class=widget_class,
        plugin_name="test",
        metadata=meta,
    )


@pytest.fixture()
def panel(qapp):
    host = QWidget()
    host.resize(1200, 800)
    host.show()  # 顶层窗口 isVisible 依赖父链可见
    p = WorkbenchPanel(host)
    p.show()
    yield p
    p.setParent(None)
    p.deleteLater()
    host.deleteLater()


# ── 基本几何 / 形态 ──


def test_width_bounds_applied(panel):
    """嵌入式：宽度交给外层 splitter 拖拽，panel 自身只给 min/max 约束"""
    assert panel.minimumWidth() == PANEL_WIDTH_MIN
    assert panel.maximumWidth() == PANEL_WIDTH_MAX
    assert PANEL_WIDTH_MIN < PANEL_WIDTH_DEFAULT < PANEL_WIDTH_MAX


def test_panel_transparent_background(panel):
    assert "background: transparent" in panel.styleSheet()


def test_panel_not_native_window(panel):
    """WA_NativeWindow 会吞 WM_NCHITTEST（主窗口无法 resize），必须未设置"""
    assert not panel.testAttribute(Qt.WA_NativeWindow)


def test_panel_has_no_raise_timer(panel):
    """嵌入式方案不需要 raise 定时器（悬浮方案的历史包袱）"""
    assert not hasattr(panel, "_raise_timer")


def test_refresh_style_idempotent(panel):
    panel.refresh_style()
    panel.refresh_style()
    panel.refresh_theme()  # ThemeManager 协议入口


# ── 空态 / 插件页装配 ──


def test_empty_state_has_no_tabs(panel):
    """未注册任何插件页：无页签，stack 内为空态页"""
    assert panel._tab_ids == []
    assert panel.default_page_id() is None
    assert panel._stack.indexOf(panel._empty_page) == 0


def test_plugin_pages_ordered_by_order_hint(panel):
    """页序 = (order_hint, 注册序)：注册顺序与展示顺序解耦"""
    panel.sync_plugin_pages([_info("c", "C页", order_hint=30), _info("a", "A页", order_hint=0), _info("b", "B页", order_hint=10)])
    assert panel._tab_ids == ["a", "b", "c"]
    # stack 顺序与页签顺序严格一致
    for idx, pid in enumerate(["a", "b", "c"]):
        assert panel._stack.indexOf(panel._plugin_widgets[pid]) == idx


@pytest.mark.parametrize("last_is_user", [True, False])
def test_last_selection_survives_pending_slide(panel, qtbot, monkeypatch, last_is_user):
    from app.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: True))
    panel.sync_plugin_pages([_info("a", "A页"), _info("b", "B页")])
    panel.set_current_tab(0)
    panel.set_current_tab(1, user=True)
    assert panel._slide.is_running()
    panel.set_current_tab(0, user=last_is_user)
    qtbot.waitUntil(lambda: not panel._slide.is_running(), timeout=3000)
    assert panel.current_tab() == panel._stack.currentIndex() == 0
    assert panel._bottom_layout.indexOf(panel._stack) >= 0


def test_default_landing_prefers_flag_then_first(panel):
    panel.sync_plugin_pages([_info("a", "A页", order_hint=0), _info("b", "B页", order_hint=10, default=True)])
    assert panel.default_page_id() == "b"
    # 无显式标记时回落顺序第一页
    panel.sync_plugin_pages([_info("a", "A页", order_hint=0), _info("b", "B页", order_hint=10)])
    assert panel.default_page_id() == "a"

def test_apply_default_landing_switches_to_flagged_page(panel):
    """初次打开：default_landing 标记页即使排在末位也是实际落点"""
    panel.sync_plugin_pages(
        [
            _info("a", "A页", order_hint=0),
            _info("b", "B页", order_hint=10),
            _info("c", "C页", order_hint=15, default=True),
        ]
    )
    panel.set_current_tab(0)  # 模拟 reconcile 后 stack 索引漂移停在首页
    assert panel.apply_default_landing() is True
    assert panel.current_tab_id() == "c"
    assert panel._stack.currentWidget() is panel._plugin_widgets["c"]

def test_apply_default_landing_noop_without_pages(panel):
    assert panel.apply_default_landing() is False
    assert panel.current_tab_id() is None


def test_plugin_page_mount_and_unmount(panel):
    panel.sync_plugin_pages([_info("plug1", "插件页", order_hint=0)])
    assert panel._tab_id_index("plug1") == 0
    # 注销 → 页销毁，回落空态
    panel.sync_plugin_pages([])
    assert "plug1" not in panel._plugin_widgets
    assert panel._tab_ids == []


def test_mount_injects_context_and_parent(panel):
    seen = {}

    class _P(QWidget):
        def __init__(self, parent=None, context=None):
            super().__init__(parent)
            seen["parent"] = parent
            seen["context"] = context

    panel.sync_plugin_pages([_info("ctx", "上下文页", widget_class=_P)])
    assert seen["parent"] is panel._stack
    assert isinstance(seen["context"], dict)


def test_page_without_protocol_is_tolerated(panel):
    """页面缺 refresh_style / refresh_data 时面板不得抛错"""
    panel.sync_plugin_pages([_info("bare", "裸页", widget_class=_NoProtocolPage)])
    panel.refresh_style()
    panel.refresh_current_page_data()


# ── tab_id 定位 ──


def test_set_current_tab_by_id(panel):
    panel.sync_plugin_pages([_info("a", "A页", order_hint=0), _info("b", "B页", order_hint=10)])
    assert panel.current_tab_id() == "a"
    assert panel.set_current_tab_by_id("b") is True
    assert panel.current_tab_id() == "b"
    # 未知 id：不切页
    assert panel.set_current_tab_by_id("missing") is False
    assert panel.current_tab_id() == "b"


def test_set_current_tab_out_of_range_keeps_highlight(panel):
    panel.sync_plugin_pages([_info("a", "A页", order_hint=0)])
    panel.set_current_tab_by_id("a")
    panel.set_current_tab(99)  # 越界：不强行跳页，高亮与 stack 对齐
    assert panel.current_tab_id() == "a"
    assert [b._active for b in panel._tab_buttons] == [True]


# ── 通用数据刷新协议 ──


def test_refresh_current_page_data_calls_page_protocol(panel):
    panel.sync_plugin_pages([_info("a", "A页", order_hint=0), _info("b", "B页", order_hint=10)])
    page_a = panel._plugin_widgets["a"]
    page_b = panel._plugin_widgets["b"]
    panel.set_current_tab_by_id("a")
    before = page_a.data_calls
    panel.refresh_current_page_data()
    assert page_a.data_calls == before + 1
    assert page_b.data_calls == before  # 非当前页不刷新


def test_switch_tab_triggers_page_refresh(panel):
    panel.sync_plugin_pages([_info("a", "A页", order_hint=0), _info("b", "B页", order_hint=10)])
    page_b = panel._plugin_widgets["b"]
    assert page_b.data_calls == 0
    panel.set_current_tab_by_id("b")
    assert page_b.data_calls == 1  # 切页自动触发当前页自拉


def test_force_rebuild_recreates_pages(panel):
    """force=True（热重载）：销毁并重建页实例"""
    panel.sync_plugin_pages([_info("a", "A页", order_hint=0)])
    first = panel._plugin_widgets["a"]
    panel.sync_plugin_pages([_info("a", "A页", order_hint=0)], force=True)
    assert panel._plugin_widgets["a"] is not first

def test_self_heal_rebuilds_only_broken_pages(qapp):
    """★ 残缺 context 自愈只重建残缺页：完整页必须原样保留

    回归背景：旧实现一旦检出坏页就销毁**全部**插件页，会连带吃掉别的页刚收到的
    外部投递内容（如文件树页刚渲染的预览）—— 表现为「首击只打开文件树、再点一次
    才预览」。这里断言：残缺页被重建，已拿到完整 context 的页实例不变。
    """
    class _CtxHost(QWidget):
        def __init__(self):
            super().__init__()
            self.ctx = {}  # 启动期：无活跃会话窗口 → 插件页只拿到残缺 context

        def _build_ui_context(self):
            return dict(self.ctx)

    host = _CtxHost()
    host.resize(1200, 800)
    host.show()
    p = WorkbenchPanel(host)
    p.show()
    try:
        tabs = [_info("a", "A页", order_hint=0), _info("b", "B页", order_hint=10)]
        p.sync_plugin_pages(tabs)  # 两页都以残缺 context 挂载
        a1, b1 = p._plugin_widgets["a"], p._plugin_widgets["b"]
        assert p._page_context_incomplete(a1) and p._page_context_incomplete(b1)

        # b 页已拿到完整 context（等价于「刚收到外部投递内容」的页），宿主此刻也能提供 backend
        b1._context["backend"] = object()
        host.ctx = {"backend": object()}
        p.sync_plugin_pages(tabs)

        assert p._plugin_widgets["a"] is not a1, "残缺页应被自愈重建"
        assert p._plugin_widgets["b"] is b1, "完整页必须原样保留（外部投递内容不被吃掉）"
    finally:
        p.setParent(None)
        p.deleteLater()
        host.deleteLater()


# ── 卡片页签（right 容器 UI 插件卡片） ──


def test_card_tab_appended_after_plugin_pages(panel):
    panel.sync_plugin_pages([_info("a", "A页", order_hint=0), _info("b", "B页", order_hint=10)])
    card = QWidget()
    panel.open_card_tab("my-card", "卡片页", card)
    assert panel._tab_ids == ["a", "b", "my-card"]
    assert panel._tab_id_index("my-card") == 2


def test_card_tab_close_signal(panel):
    card = QWidget()
    panel.open_card_tab("my-card", "卡片页", card)
    seen = []
    panel.card_tab_close_requested.connect(seen.append)
    # 关闭钮点击 → 面板发信号（清理归 registry）
    assert panel.has_card_tab("my-card")
    assert panel._stack.currentWidget() is card and panel.current_tab() == 0
    panel.close_card_tab("my-card")
    assert panel._tab_ids == [] and panel._stack.currentWidget() is panel._empty_page
    assert not panel.has_card_tab("my-card")
    assert seen == []


# ── 任务区已迁至消息卡片内嵌看板（原工作台任务坞已移除） ──


def test_no_tasks_page_attribute(panel):
    """工作台不再持有任务区（任务看板归消息卡片 inline_todo_panel）"""
    assert not hasattr(panel, "tasks_page")
    assert not hasattr(panel, "_body_splitter")


def test_panel_has_no_todo_api(panel):
    """工作台不再暴露 update_todos（宿主改推 _sync_todo_panel）"""
    assert not hasattr(panel, "update_todos")


# ── 页签胶囊指示器：滑动段1 期间必须跟随逻辑页签 ──


def test_indicator_follows_logical_tab_during_slide(panel, monkeypatch, qapp):
    """用户点击切页 → 胶囊滑向新页签，且不会被 hover 钉位改回旧页

    ★ 曾是真实回归：胶囊的 active_geometry 回调读 ``_stack.currentIndex()``，
    而滑动是两段式，段1 期间 stack 仍是旧页 → 段间 hover sync 把动画目标
    钉回旧按钮，位移归零，观感是「tab 切换的滑动动画没了」（只有页面在滑）。
    """
    from app.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: True))
    panel.sync_plugin_pages([_info("a", "A页", order_hint=0), _info("b", "B页", order_hint=10)])
    qapp.processEvents()  # FlowLayout 落定，按钮拿到真实几何
    ctl = panel._indicator_ctl
    ctl._indicator.show()  # 瞬移分支要求可见，动画分支才成立
    target = panel._tab_buttons[1].geometry()
    assert target.width() > 0
    panel.set_current_tab(1, user=True)
    assert panel.current_tab() == 1
    assert panel._stack.currentIndex() == 0  # 段1：页面还没换
    assert ctl._anim.endValue() == target
    # 模拟段1 期间宿主推进的一拍 hover 钉位（动画在途只应重定向目标，不得瞬移）
    panel._run_tab_hover_sync()
    assert ctl._anim.endValue() == target, "胶囊目标被钉回旧页签"
    assert ctl.running


# ── 插件 UI 模块导入校验（页签来自真实插件） ──


@pytest.mark.parametrize(
    "plugin_dir",
    ["plugins/worktree-manager", "plugins/history-manager"],
)
def test_plugin_ui_module_importable(plugin_dir):
    """插件 ui/__init__.py 应存在且暴露 register_ui 函数"""
    import importlib.util

    ui_init = os.path.join(_REPO_ROOT, plugin_dir, "ui", "__init__.py")
    assert os.path.exists(ui_init), f"plugin ui module missing: {ui_init}"
    spec = importlib.util.spec_from_file_location(
        f"_probe_{os.path.basename(plugin_dir)}", ui_init, submodule_search_locations=[os.path.dirname(ui_init)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    assert callable(getattr(module, "register_ui", None))
