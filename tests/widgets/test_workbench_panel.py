# -*- coding: utf-8 -*-
"""WorkbenchPanel（右侧工作台）回归测试 — 浏览器式页签 + 开始页模型

模型：
- 初始一个「开始页」页签（``start-<n>``）：注册的插件不再默认铺成页签
- 点插件 → 加载到当前开始页（原位变身，不新增 tab）；已开则切过去
- ``+`` 新建开始页；每个页签可关；关掉最后一个回落新开始页
- 卡片页（right 容器卡片等）：当前是开始页时原位加载，否则追加
- ``sync_plugin_pages`` 只同步「可打开的插件清单」与已开页标题/归属

覆盖：初始态、插件按需打开与关闭、卸载、强制重建、残缺 context 自愈、
      context 注入、通用 refresh_data 协议、卡片页签、指示器滑动、开始页条目。
"""

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, ".")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QFrame, QLabel, QWidget  # noqa: E402

from plugins.qt_frontend.widgets.workbench_panel import (  # noqa: E402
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


def _open_ab(panel):
    """打开 a、b 两个插件页：先 a（吃掉初始开始页），再 + 开始页打开 b"""
    panel.sync_plugin_pages([_info("a", "A页"), _info("b", "B页", order_hint=10)])
    assert panel.open_plugin_page("a")
    panel.open_start_tab()
    assert panel.open_plugin_page("b")
    assert panel._tab_ids == ["a", "b"]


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


def test_new_tab_button_follows_last_tab(panel, qtbot):
    """已有开始页时「+」隐藏；开始页被吃掉后「+」紧跟最右页签（主流浏览器样式）"""
    panel.setFixedWidth(520)
    panel.show()
    qtbot.wait(30)
    btn = panel._new_tab_button
    assert btn.isHidden(), "有开始页时新建按钮应隐藏"
    assert panel._tab_ids == ["start-1"]

    # 打开插件（吃掉开始页）→ + 重新出现，且紧跟最右页签
    panel.sync_plugin_pages([_info("a", "A页")])
    panel.open_plugin_page("a")
    qtbot.wait(30)
    assert not btn.isHidden()
    last = panel._tab_buttons[-1]
    right = last.mapTo(panel._tab_bar_host, last.rect().topRight()).x()
    assert 0 < btn.x() - right <= 16, (btn.x(), right)
    assert btn.x() < panel._tab_bar_host.width() - 80, "页签少时 + 不应贴到行末"

    # 新建开始页后 + 再次隐藏
    panel._on_new_tab_button()
    qtbot.wait(30)
    assert panel._tab_ids == ["a", "start-2"]
    assert btn.isHidden()


# ── 初始态：开始页 ──

def test_initial_tab_is_start_page(panel):
    assert panel._tab_ids == ["start-1"]
    assert panel.current_tab_id() == "start-1"
    assert "start-1" in panel._start_tabs
    assert panel._stack.currentWidget() is panel._start_tabs["start-1"]


def test_tab_icons_start_and_plugin(panel, qapp):
    """页签图标：开始页=指南针（资源就绪）；插件 tab 接上 icon_provider"""
    start_btn = panel._tab_buttons[0]
    assert start_btn._icon_label is not None
    pm = start_btn._icon_label.pixmap()
    assert pm is not None and not pm.isNull(), "指南针图标资源未加载"

    panel.sync_plugin_pages([_info("a", "A页")])
    assert panel.open_plugin_page("a")
    btn = panel._tab_buttons[0]
    assert btn._icon_label is not None
    assert btn._icon_provider is not None


def test_sync_plugin_pages_does_not_auto_open_tabs(panel):
    """注册插件只进入开始页清单，不自动铺成页签"""
    panel.sync_plugin_pages(
        [_info("c", "C页", order_hint=30), _info("a", "A页", order_hint=0), _info("b", "B页", order_hint=10)]
    )
    assert panel._tab_ids == ["start-1"]
    assert panel._plugin_widgets == {}
    assert [e["title"] for e in panel._start_page_entries()] == ["A页", "B页", "C页"]


# ── 打开 / 关闭插件页 ──

def test_open_plugin_replaces_current_start_tab(panel):
    """点插件 → 直接加载到当前开始页（同一 tab 原位变身，不新开 tab）"""
    panel.sync_plugin_pages([_info("a", "A页"), _info("b", "B页", order_hint=10)])
    assert panel.open_plugin_page("a") is True
    assert panel._tab_ids == ["a"]
    assert panel._tab_labels == ["A页"]
    assert panel.current_tab_id() == "a"
    assert panel._start_tabs == {}
    assert panel._stack.currentWidget() is panel._plugin_widgets["a"]
    assert panel._stack.indexOf(panel._plugin_widgets["a"]) == 0


def test_open_start_tab_and_open_plugin_into_it(panel):
    panel.sync_plugin_pages([_info("a", "A页"), _info("b", "B页", order_hint=10)])
    panel.open_plugin_page("a")
    sid = panel.open_start_tab()
    assert sid == "start-2"
    assert panel._tab_ids == ["a", "start-2"]
    assert panel.current_tab_id() == "start-2"
    assert panel.open_plugin_page("b") is True
    assert panel._tab_ids == ["a", "b"]
    assert panel._tab_labels == ["A页", "B页"]
    assert panel.current_tab_id() == "b"
    assert panel._start_tabs == {}


def test_open_existing_plugin_activates_tab(panel):
    panel.sync_plugin_pages([_info("a", "A页"), _info("b", "B页", order_hint=10)])
    panel.open_plugin_page("a")
    panel.open_start_tab()
    assert panel.open_plugin_page("a") is True
    assert panel._tab_ids == ["a", "start-2"]
    assert panel.current_tab_id() == "a"


def test_open_unknown_plugin_returns_false(panel):
    assert panel.open_plugin_page("missing") is False
    assert panel._tab_ids == ["start-1"]


def test_close_plugin_tab_selects_neighbor(panel):
    _open_ab(panel)
    assert panel.current_tab_id() == "b"
    panel._on_tab_close_requested("b")
    assert panel._tab_ids == ["a"]
    assert panel.current_tab_id() == "a"
    # 关闭非当前页：当前不变
    panel.open_start_tab()
    panel.set_current_tab_by_id("a")
    panel._on_tab_close_requested("start-3")
    assert panel._tab_ids == ["a"]
    assert panel.current_tab_id() == "a"


def test_close_child_returns_to_opener_after_switch_and_reorder(panel):
    _open_ab(panel)
    panel._on_tab_clicked("a")
    panel.open_card_tab("child", "链接", QWidget())
    assert panel._tab_ids == ["a", "b", "child"]
    panel._on_tab_clicked("b")
    panel._on_tab_clicked("child")
    panel._reorder_tab("child", 0)
    panel._reorder_tab("a", 2)
    assert panel._tab_ids == ["child", "b", "a"]
    changed = []
    panel.current_tab_changed.connect(changed.append)
    panel.close_card_tab("child", user=True)
    assert panel.current_tab_id() == "a"
    assert panel._stack.currentWidget() is panel.get_plugin_page("a")
    assert changed == [1]


@pytest.mark.parametrize("kind", ["start", "workbench", "card"])
def test_new_start_and_its_replacement_keep_opener(panel, kind):
    _open_ab(panel)
    panel.sync_plugin_pages([_info(pid, pid) for pid in "abc"])
    panel._on_tab_clicked("a")
    panel._on_new_tab_button()
    if kind == "workbench":
        panel.open_plugin_page("c")
    elif kind == "card":
        panel.open_card_tab("c", "网页", QWidget())
    if kind == "card":
        panel.close_card_tab("c", user=True)
    else:
        panel._on_tab_close_requested(panel.current_tab_id())
    assert panel.current_tab_id() == "a"


def test_closing_background_opener_keeps_child_and_skips_closed_parent(panel):
    _open_ab(panel)
    panel._on_tab_clicked("a")
    panel.open_card_tab("parent", "父页", QWidget())
    panel.open_card_tab("child", "子页", QWidget())
    panel.close_card_tab("parent", user=True)
    assert panel.current_tab_id() == "child"
    panel.open_card_tab("parent", "同名新页", QWidget())
    panel._on_tab_clicked("child")
    panel.close_card_tab("child", user=True)
    assert panel.current_tab_id() == "a"


def test_opener_belongs_to_conversation(panel):
    panel.switch_scope("one")
    _open_ab(panel)
    panel._on_tab_clicked("a")
    panel.open_start_tab()
    panel.switch_scope("two")
    _open_ab(panel)
    panel.open_start_tab()
    panel._on_tab_close_requested(panel.start_tab_id())
    assert panel.current_tab_id() == "b"
    panel.switch_scope("one")
    panel._on_tab_clicked(panel.start_tab_id())
    panel._on_tab_close_requested(panel.start_tab_id())
    assert panel.current_tab_id() == "a"


def test_close_last_tab_creates_new_start_page(panel):
    panel.sync_plugin_pages([_info("a", "A页")])
    panel.open_plugin_page("a")
    assert panel._tab_ids == ["a"]
    panel._on_tab_close_requested("a")
    assert panel._tab_ids == ["start-2"]
    assert panel.current_tab_id() == "start-2"


def test_start_page_is_singleton_and_new_button_noop(panel):
    """开始页至多一个：已有开始页时点 + 不新建、不切页"""
    assert panel.start_tab_id() == "start-1"
    assert panel._new_tab_button.isHidden(), "有开始页时 + 隐藏"
    panel._on_new_tab_button()
    assert panel._tab_ids == ["start-1"]
    assert panel.current_tab_id() == "start-1"
    assert panel.open_start_tab() == "start-1"  # 已存在则原样返回
    assert panel._tab_ids == ["start-1"]

    panel.sync_plugin_pages([_info("a", "A页")])
    panel.open_plugin_page("a")  # 开始页被插件页吃掉 → + 重新出现
    assert panel.start_tab_id() is None
    assert not panel._new_tab_button.isHidden()
    panel._on_new_tab_button()  # 此时允许新建
    assert panel._tab_ids == ["a", "start-2"]
    assert panel.current_tab_id() == "start-2"
    assert panel._new_tab_button.isHidden()

    panel.set_current_tab_by_id("a")
    panel._on_new_tab_button()  # 已有开始页（非当前）→ 仍无反应，不切页
    assert panel._tab_ids == ["a", "start-2"]
    assert panel.current_tab_id() == "a"


def test_close_start_tab_then_plus_creates_new(panel):
    panel.sync_plugin_pages([_info("a", "A页")])
    panel.open_plugin_page("a")
    panel._on_new_tab_button()  # [a, start-2]
    panel._on_tab_close_requested("start-2")  # 关闭唯一开始页
    assert panel._tab_ids == ["a"]
    assert panel.start_tab_id() is None
    panel._on_new_tab_button()  # 关闭后才能再建
    assert panel._tab_ids == ["a", "start-3"]
    assert panel.current_tab_id() == "start-3"


def test_close_only_start_tab_emits_close_requested_without_removing_tab(panel):
    requested: list = []
    panel.close_requested.connect(lambda: requested.append(True))
    assert panel._tab_ids == ["start-1"]

    panel._on_tab_close_requested("start-1")
    assert requested == [True]
    assert panel._tab_ids == ["start-1"]
    assert panel.start_tab_id() == "start-1"
    assert panel.current_tab_id() == "start-1"

    # 非用户路径（作用域收敛等）保持在只有开始页时的兜底行为
    requested.clear()
    panel._close_start_tab("start-1", user=False)
    assert requested == []
    assert panel._tab_ids[0].startswith("start-")


def test_unregister_closes_open_plugin_tab(panel):
    panel.sync_plugin_pages([_info("a", "A页")])
    panel.open_plugin_page("a")
    assert panel._tab_ids == ["a"]
    panel.sync_plugin_pages([])
    assert "a" not in panel._plugin_widgets
    assert panel._start_tabs
    assert panel._tab_ids[0].startswith("start-")


# ── 默认落点（开始页）──

def test_default_landing_is_start_page(panel):
    panel.sync_plugin_pages([_info("a", "A页"), _info("b", "B页", order_hint=10)])
    panel.open_plugin_page("a")
    panel.open_start_tab()  # [a, start-2]
    panel.set_current_tab_by_id("a")
    assert panel.default_page_id() == "start-2"
    assert panel.apply_default_landing() is True
    assert panel.current_tab_id() == "start-2"


def test_apply_default_landing_creates_start_when_missing(panel):
    panel.sync_plugin_pages([_info("a", "A页")])
    panel.open_plugin_page("a")  # 初始开始页已被插件页吃掉
    assert panel._tab_ids == ["a"]
    assert panel.apply_default_landing() is True
    assert panel.current_tab_id() == "start-2"
    assert panel._tab_ids == ["a", "start-2"]


# ── 对话标签页作用域（per-tab 独立）──

def test_scope_switch_isolates_tabs_per_tab(panel):
    """不同对话标签页的右侧页签互相独立；新标签页不继承上一个的 tab"""
    panel.sync_plugin_pages([_info("a", "A页"), _info("b", "B页", order_hint=10)])
    panel.switch_scope("w1")
    assert panel._tab_ids == ["start-1"]
    assert panel.open_plugin_page("a")  # w1: [a]
    assert panel._tab_ids == ["a"]

    # 新建对话标签页：只有一个开始页，不保留上一个标签页打开过的 tab
    panel.switch_scope("w2")
    assert panel._plugin_widgets == {}
    assert panel.start_tab_id() is not None
    assert panel._tab_ids == [panel.start_tab_id()]

    # 切回 w1：恢复 w1 的 [a]
    panel.switch_scope("w1")
    assert panel._tab_ids == ["a"]
    assert panel.start_tab_id() is None

    # 再切 w2：仍然只有开始页
    panel.switch_scope("w2")
    assert panel._plugin_widgets == {}
    assert panel._tab_ids == [panel.start_tab_id()]


def test_scope_switch_restores_plugins_and_start(panel):
    panel.sync_plugin_pages([_info("a", "A页"), _info("b", "B页", order_hint=10)])
    panel.switch_scope("w1")
    panel.open_plugin_page("a")  # [a]
    panel.open_start_tab()  # [a, start-2]
    panel.open_plugin_page("b")  # [a, b]
    assert panel._tab_ids == ["a", "b"]

    panel.switch_scope("w2")
    assert panel._tab_ids == [panel.start_tab_id()]

    panel.switch_scope("w1")
    assert panel._tab_ids == ["a", "b"]

    # w1 带开始页的状态也能还原
    panel.open_start_tab()
    start_id = panel.start_tab_id()
    assert panel._tab_ids == ["a", "b", start_id]
    panel.switch_scope("w2")
    assert panel.start_tab_id() is not None
    assert panel._tab_ids == [panel.start_tab_id()]
    panel.switch_scope("w1")
    assert panel.start_tab_id() is not None
    assert {"a", "b"} <= set(panel._tab_ids)


def test_drop_scope_forgets_state(panel):
    panel.sync_plugin_pages([_info("a", "A页")])
    panel.switch_scope("w1")
    panel.open_plugin_page("a")
    panel.drop_scope("w1")
    assert "w1" not in panel._scope_tabs
    assert panel._scope is None


# ── context 注入 / 通用协议 ──

def test_open_plugin_injects_context_and_parent(panel):
    seen = {}

    class _P(QWidget):
        def __init__(self, parent=None, context=None):
            super().__init__(parent)
            seen["parent"] = parent
            seen["context"] = context

    panel.sync_plugin_pages([_info("ctx", "上下文页", widget_class=_P)])
    assert panel.open_plugin_page("ctx") is True
    assert seen["parent"] is panel._stack
    assert isinstance(seen["context"], dict)


def test_page_without_protocol_is_tolerated(panel):
    """页面缺 refresh_style / refresh_data 时面板不得抛错"""
    panel.sync_plugin_pages([_info("bare", "裸页", widget_class=_NoProtocolPage)])
    assert panel.open_plugin_page("bare")
    panel.refresh_style()
    panel.refresh_current_page_data()


# ── tab_id 定位 ──

def test_set_current_tab_by_id(panel):
    _open_ab(panel)
    assert panel.current_tab_id() == "b"
    assert panel.set_current_tab_by_id("a") is True
    assert panel.current_tab_id() == "a"
    # 未知 id：不切页
    assert panel.set_current_tab_by_id("missing") is False
    assert panel.current_tab_id() == "a"


def test_set_current_tab_out_of_range_keeps_highlight(panel):
    _open_ab(panel)
    assert panel.set_current_tab_by_id("a")
    panel.set_current_tab(99)  # 越界：不强行跳页，高亮与 stack 对齐
    assert panel.current_tab_id() == "a"
    assert [b._active for b in panel._tab_buttons] == [True, False]


# ── 通用数据刷新协议 ──

def test_refresh_current_page_data_calls_page_protocol(panel):
    _open_ab(panel)
    page_a = panel._plugin_widgets["a"]
    page_b = panel._plugin_widgets["b"]
    assert panel.set_current_tab_by_id("a")
    before = page_a.data_calls
    panel.refresh_current_page_data()
    assert page_a.data_calls == before + 1
    assert page_b.data_calls <= before + 1  # 非当前页不刷新（切换时曾刷过一次）


def test_switch_tab_triggers_page_refresh(panel):
    _open_ab(panel)
    page_b = panel._plugin_widgets["b"]
    assert panel.set_current_tab_by_id("a")
    before = page_b.data_calls
    assert panel.set_current_tab_by_id("b")
    assert page_b.data_calls == before + 1  # 切页自动触发当前页自拉


def test_force_rebuild_recreates_pages(panel):
    """force=True（热重载）：已打开插件页原位重建，页签位置不变"""
    panel.sync_plugin_pages([_info("a", "A页")])
    panel.open_plugin_page("a")
    first = panel._plugin_widgets["a"]
    panel.sync_plugin_pages([_info("a", "A页")], force=True)
    assert panel._plugin_widgets["a"] is not first
    assert panel._tab_ids == ["a"]
    assert panel.current_tab_id() == "a"


def test_self_heal_rebuilds_only_broken_pages(qapp):
    """★ 残缺 context 自愈只重建已打开的残缺页：完整页必须原样保留

    回归背景：旧实现一旦检出坏页就销毁**全部**插件页，会连带吃掉别的页刚收到的
    外部投递内容（如文件树页刚渲染的预览）。这里断言：残缺页被重建，已拿到完整
    context 的页实例不变。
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
        p.sync_plugin_pages(tabs)
        assert p.open_plugin_page("a")
        p.open_start_tab()
        assert p.open_plugin_page("b")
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


# ── 卡片页签（right 容器 UI 插件卡片等）──

def test_card_tab_in_start_replaces_start(panel):
    """当前是开始页 → 卡片原位加载（同插件页口径）"""
    card = QWidget()
    panel.open_card_tab("my-card", "卡片页", card)
    assert panel._tab_ids == ["my-card"]
    assert panel._tab_labels == ["卡片页"]
    assert panel.current_tab_id() == "my-card"
    assert panel._stack.currentWidget() is card


def test_card_tab_appends_when_not_on_start(panel):
    panel.sync_plugin_pages([_info("a", "A页")])
    panel.open_plugin_page("a")  # 当前 = 插件页（非开始页）
    card = QWidget()
    panel.open_card_tab("my-card", "卡片页", card)
    assert panel._tab_ids == ["a", "my-card"]
    assert panel._tab_id_index("my-card") == 1
    assert panel.current_tab_id() == "my-card"


def test_card_tab_reopen_existing_activates(panel):
    _open_ab(panel)
    card = QWidget()
    panel.open_card_tab("my-card", "卡片页", card)
    panel.set_current_tab_by_id("a")
    panel.open_card_tab("my-card", "卡片页", card)
    assert panel._tab_ids == ["a", "b", "my-card"]
    assert panel.current_tab_id() == "my-card"


def test_card_tab_close_signal(panel):
    card = QWidget()
    panel.open_card_tab("my-card", "卡片页", card)
    seen = []
    panel.card_tab_close_requested.connect(seen.append)
    assert panel.has_card_tab("my-card")
    # 页签 × → 无 on_close 时发信号交 registry 清理（面板不自行摘除）
    panel._on_tab_close_requested("my-card")
    assert seen == ["my-card"]
    assert panel.has_card_tab("my-card")
    # registry 收到信号后调 close_card_tab 摘除；空栈回落新开始页
    assert panel.close_card_tab("my-card") is True
    assert not panel.has_card_tab("my-card")
    assert panel._tab_ids == ["start-2"]
    assert panel._stack.currentWidget() is panel._start_tabs["start-2"]


# ── 开始页条目（常驻右侧 + 右侧容器卡片）──

def test_start_entries_include_right_container_cards(panel, monkeypatch):
    from plugins.qt_frontend import ui_plugin_registry as reg_mod

    class _FakeReg:
        def get_floating_cards(self):
            return {
                "browser": SimpleNamespace(container="right", title="浏览器", plugin_name="system-browser", metadata={}),
                "leftcard": SimpleNamespace(container="left", title="左侧", plugin_name="x", metadata={}),
                "subagent": SimpleNamespace(
                    container="right", title="子代理会话", plugin_name="system-subagent", metadata={"hide_sidebar": True}
                ),
            }

        def get_region_entries(self, _region):
            return []

    monkeypatch.setattr(reg_mod.UIPluginRegistry, "get_instance", staticmethod(lambda: _FakeReg()))
    panel.sync_plugin_pages([_info("a", "A页")])
    entries = panel._start_page_entries()
    assert [e["key"] for e in entries] == ["workbench:a", "card:browser"]
    assert entries[0]["kind"] == "workbench" and entries[1]["kind"] == "card"
    assert entries[1]["title"] == "浏览器"


def test_recent_plugins_remember_real_entries_only(panel, monkeypatch, tmp_path):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.foundation.utils import app_state
    from plugins.qt_frontend.widgets.workbench_start_page import _recent_plugins

    monkeypatch.setattr(app_state, "_cache", {})
    monkeypatch.setattr(app_state, "_state_file", lambda: tmp_path / "state.json")
    cards = {
        "tool": SimpleNamespace(container="right", plugin_name="tool", metadata={}),
        "browser": SimpleNamespace(container="right", plugin_name="web", metadata={"launcher_command": "browser"}),
        "internal": SimpleNamespace(container="right", plugin_name="tool", metadata={"hide_sidebar": True}),
    }
    monkeypatch.setattr(UIPluginRegistry, "get_floating_cards", lambda self: cards)
    _open_ab(panel)
    panel.open_card_tab("tool", "工具", QWidget())
    panel.open_card_tab("plugin-tab:web:dynamic", "临时网页", QWidget(), plugin_name="web")
    panel.open_card_tab("internal", "内部卡片", QWidget())
    panel.open_card_tab("background", "后台恢复", QWidget(), activate=False)
    panel._on_tab_clicked("a")
    panel._on_tab_close_requested("a")
    monkeypatch.setattr(app_state, "_cache", None)
    assert _recent_plugins() == ["workbench:a", "card:browser", "card:tool", "workbench:b"]


def test_start_entries_apply_saved_prefs(panel, monkeypatch):
    import plugins.qt_frontend.widgets.workbench_panel as wp

    monkeypatch.setattr(
        wp, "_load_start_prefs", lambda: {"order": ["workbench:b", "workbench:a"], "hidden": ["workbench:a"]}
    )
    panel.sync_plugin_pages([_info("a", "A页"), _info("b", "B页", order_hint=10)])
    entries = panel._start_page_entries()
    assert [e["key"] for e in entries] == ["workbench:b", "workbench:a"]
    assert [e["hidden"] for e in entries] == [False, True]


def test_start_page_refresh_keeps_entries_in_sync(panel):
    panel.sync_plugin_pages([_info("a", "A页")])
    page = panel._start_tabs["start-1"]
    assert page._entries and page._entries[0]["title"] == "A页"
    panel.sync_plugin_pages([_info("a", "A页"), _info("b", "B页", order_hint=10)])
    assert [e["title"] for e in page._entries] == ["A页", "B页"]


# ── 页签胶囊指示器：滑动段1 期间必须跟随逻辑页签 ──

def test_indicator_follows_logical_tab_during_slide(panel, monkeypatch, qapp):
    """用户点击切页 → 胶囊滑向新页签，且不会被 hover 钉位改回旧页

    ★ 曾是真实回归：胶囊的 active_geometry 回调读 ``_stack.currentIndex()``，
    而滑动是两段式，段1 期间 stack 仍是旧页 → 段间 hover sync 把动画目标
    钉回旧按钮，位移归零，观感是「tab 切换的滑动动画没了」（只有页面在滑）。
    """
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: True))
    _open_ab(panel)
    panel.set_current_tab(0)
    qapp.processEvents()  # 布局落定，按钮拿到真实几何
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


@pytest.mark.parametrize("last_is_user", [True, False])
def test_last_selection_survives_pending_slide(panel, qtbot, monkeypatch, last_is_user):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: True))
    _open_ab(panel)
    panel.set_current_tab(0)
    panel.set_current_tab(1, user=True)
    assert panel._slide.is_running()
    panel.set_current_tab(0, user=last_is_user)
    qtbot.waitUntil(lambda: not panel._slide.is_running(), timeout=3000)
    assert panel.current_tab() == panel._stack.currentIndex() == 0
    assert panel._bottom_layout.indexOf(panel._stack) >= 0


def test_direct_selection_cancels_stale_refresh_and_preserves_stretch(panel, qapp, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: True))
    _open_ab(panel)
    panel.set_current_tab(0)
    qapp.processEvents()
    stack = panel._stack
    page = stack.widget(1)
    before = page.data_calls
    origin = stack.geometry()
    panel.set_current_tab(1, user=True)
    panel._slide._anim.setCurrentTime(16)
    assert stack.x() < origin.x()
    panel.set_current_tab(0)
    assert not panel._slide.is_running() and stack.currentIndex() == 0
    assert page.data_calls == before and stack.geometry() == origin
    assert panel._bottom_layout.stretch(panel._bottom_layout.indexOf(stack)) == 1


# ── 其他契约 ──

def test_no_tasks_page_attribute(panel):
    """工作台不再持有任务区（任务列表归 system-core 插件的卡片内嵌面板）"""
    assert not hasattr(panel, "tasks_page")
    assert not hasattr(panel, "_body_splitter")


def test_panel_has_no_todo_api(panel):
    """工作台不再暴露 update_todos（任务列表由 system-core 插件投影到消息卡片）"""
    assert not hasattr(panel, "update_todos")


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
