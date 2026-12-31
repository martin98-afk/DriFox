# -*- coding: utf-8 -*-
"""单窗口新建会话性能基线与功能回归。

在 Qt 离屏环境先构造真实窗口，单独记录首次工作目录同步和延迟提示安装。
随后测量 spawn_tab 调用到新会话绑定且欢迎卡和目录就绪，按轮记录各阶段。
复用窗口或工作目录时，对应的未执行阶段记为 null。基线 JSON 写入 pytest 临时目录。
"""

import json
import os
import re
import statistics
import sys
import time
from datetime import datetime

import pytest

# ── Qt 属性必须在 QApplication 创建前设置（与 main.py 对齐）──────────────────
from PyQt5.QtCore import QCoreApplication, QEvent, QEventLoop, Qt, QTimer
from PyQt5.QtWidgets import QApplication, QWidget

if QApplication.instance() is None:
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)

N_ROUNDS = 25
SPAWN_TIMEOUT_S = 20.0  # 单轮哨兵等待上限


def _drain(ms: int) -> None:
    """驱动事件循环 ms 毫秒，让 QTimer/singleShot 回调落地"""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


class FakePage(QWidget):
    """main.py 同款 FakePage（独立窗口模式占位页）"""

    def __init__(self):
        super().__init__()
        from plugins.foundation.utils.config import Settings
        from plugins.qt_frontend.qt import setFontFamilies

        self.cfg = Settings.get_instance()
        setFontFamilies([self.cfg.llm_font_family.value])

    def isActiveWindow(self):
        return True

    @property
    def workflow_name(self):
        return "standalone_llm_chatter"

    @property
    def global_variables_changed(self):
        class FakeSignal:
            def connect(self, *args, **kwargs):
                pass

        return FakeSignal()

    def setUpdatesEnabled(self, enable):
        pass

    def update(self, *args, **kwargs):
        pass

    def show_splitter(self):
        pass

    def hide_splitter(self):
        pass


# ── setStyleSheet 同步段计数（批2 样式收敛基线）─────────────────────────
_ss_counter = {"sync": 0, "on": False}
_ss_frames = {}  # {(file, funcname): count}（批2 重复链验证门）


def _install_ss_counter(mp):
    """QFrame、QLabel 和 QPushButton 都继承这个方法，逐层包装会重复计数。"""
    original = QWidget.setStyleSheet

    def counted(self, sheet):
        if _ss_counter["on"]:
            _ss_counter["sync"] += 1
            # 仅读最近的业务调用帧，避免测量期间为每次改样式生成完整调用栈。
            frame = sys._getframe(1)
            while frame is not None:
                code = frame.f_code
                filename = os.path.basename(code.co_filename)
                if not filename.startswith("Qt") and code.co_filename != __file__:
                    key = filename, code.co_name
                    _ss_frames[key] = _ss_frames.get(key, 0) + 1
                    break
                frame = frame.f_back
        return original(self, sheet)

    mp.setattr(QWidget, "setStyleSheet", counted)


_PERF_LOG_RE = re.compile(
    r"auto_save=(\d+)ms\s+cache_cards=(\d+)ms\s+backend_create=(\d+)ms\s+ui_cleanup=(\d+)ms\s+total=(\d+)ms"
)


def _install_timing_hooks(monkeypatch):
    """记录当前轮各阶段，按窗口分开，避免后台视图的回调混入。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    stages = {}

    def wrap(cls, name, key):
        original = getattr(cls, name)

        def timed(self, *args, **kwargs):
            start = time.perf_counter()
            result = original(self, *args, **kwargs)
            end = time.perf_counter()
            win = self
            if name == "add_window":
                win = args[0] if args else kwargs["window"]
            if name == "_sync_working_directory" and not _workdir_ready(win):
                return result
            record = stages.setdefault(id(win), {})
            record.setdefault(key, round((end - start) * 1000, 3))
            if name == "_create_new_session":
                record["session_id"] = self._current_session_id
            elif name == "_sync_working_directory":
                record.setdefault("workdir_ready_at", end)
            return result

        monkeypatch.setattr(cls, name, timed)

    wrap(OpenAIChatToolWindow, "__init__", "window_init_ms")
    wrap(OpenAIChatToolWindow, "_create_new_session", "create_session_ms")
    wrap(OpenAIChatToolWindow, "_show_initial_welcome", "welcome_render_ms")
    wrap(OpenAIChatToolWindow, "_sync_working_directory", "workdir_sync_ms")
    wrap(TabManagerWindow, "add_window", "add_window_ms")
    return stages


def _median_safe(vals):
    """中位数（忽略 None；全 None 返回 None）"""
    vals = [v for v in vals if v is not None]
    return round(statistics.median(vals), 1) if vals else None


def _p25(vals):
    """P25（inclusive 法），轮数 >=4 时稳定"""
    return statistics.quantiles(vals, n=4, method="inclusive")[0]


def _workdir_ready(win):
    resources = win.backend.tool_resources
    workdir = win._get_current_workdir() if resources is not None else ""
    return bool(workdir) and resources.get_workdir() == workdir


def _welcome_ready(win):
    card = win._welcome_card_cache.get(win._window_id)
    return (
        card is not None
        and not getattr(win, "_welcome_render_pending", False)
        and win.chat_layout.indexOf(card) >= 0
        and card.isVisible()
    )


def _wait_new_tab_ready(win, timeout_s: float = SPAWN_TIMEOUT_S):
    """按实际挂载的欢迎卡片和当前工作目录判断就绪，允许复用已有控件。"""
    deadline = time.perf_counter() + timeout_s
    while not (_welcome_ready(win) and _workdir_ready(win)):
        if time.perf_counter() >= deadline:
            return False
        _drain(10)
    return True


def _spawn_and_measure(tm, source, stages, detail):
    """逐轮清空阶段和日志，计入 spawn 同步段并等待本轮新会话真正就绪。"""
    previous = source._current_session_id
    stages.clear()
    detail.clear()
    _ss_counter["sync"] = 0
    _ss_frames.clear()
    start = time.perf_counter()
    _ss_counter["on"] = True
    try:
        win = tm.spawn_tab(source, new_session=True)
    finally:
        _ss_counter["on"] = False
    returned = time.perf_counter()
    assert win is source and win._current_session_id != previous
    deadline = start + SPAWN_TIMEOUT_S
    while not _workdir_ready(win):
        if time.perf_counter() >= deadline:
            pytest.fail("20s 内工作目录未就绪")
        _drain(10)
    workdir_ready = time.perf_counter()
    assert _wait_new_tab_ready(win, deadline - workdir_ready), "20s 内欢迎卡片未挂载"
    ready = time.perf_counter()
    assert ready <= deadline
    assert win.backend.selected_session_id == win._current_session_id
    record = stages[id(win)]
    assert record["session_id"] == win._current_session_id, "计时记录必须来自本轮会话"
    assert detail, "本轮没有收到会话创建日志"
    return {
        "window_init_ms": record.get("window_init_ms"),
        "add_window_ms": record.get("add_window_ms"),
        "sync_ms": round((returned - start) * 1000, 3),
        "create_session_ms": record["create_session_ms"],
        "create_session_detail": dict(detail),
        "welcome_render_ms": record.get("welcome_render_ms"),
        "workdir_sync_ms": record.get("workdir_sync_ms"),
        "async_chain_ms": round((workdir_ready - returned) * 1000, 3),
        "total_ms": round((ready - start) * 1000, 3),
        "setstylesheet_sync": _ss_counter["sync"],
        "session_id": win._current_session_id,
    }


# ── module 级环境：真实 TabManagerWindow + 预热窗口 ─────────────────────────


@pytest.fixture(scope="module")
def tab_env():
    from loguru import logger

    from plugins.qt_frontend.utils.render_env import apply_render_env, default_config_path

    # 渲染环境 → 环境变量（QT_OPENGL=angle 等，绕开 Intel OpenGL ICD 崩溃路径）
    apply_render_env(default_config_path())
    for _k in ("QSG_RHI", "QSG_RHI_BACKEND"):
        os.environ.pop(_k, None)

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    app.setStyle("Fusion")

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    # module 级手动 monkeypatch（monkeypatch fixture 是 function 级，scope 冲突）
    mp = pytest.MonkeyPatch()
    stages = _install_timing_hooks(mp)
    _install_ss_counter(mp)

    detail = {}

    def capture(message):
        if match := _PERF_LOG_RE.search(message):
            fields = ("auto_save", "cache_cards", "backend_create", "ui_cleanup", "sum_total")
            detail.update(zip(fields, map(int, match.groups())))

    sink_id = logger.add(capture, level="INFO", filter=lambda rec: "[Perf-CreateSession]" in rec["message"])
    tm = TabManagerWindow.create_instance()
    tm.complete_construction()

    # stub 网络类延迟预热（与新建标签页链路无关，避免污染计时/引入抖动）
    mp.setattr(OpenAIChatToolWindow, "_start_models_dev_sync", lambda self: None, raising=False)

    # 工具栏构造时已捕获函数。先接入探针并执行原函数，保留真实延迟安装。
    from plugins.qt_frontend.widgets import simple_hover_tooltip as tips

    calls = []
    install = tips.batch_install_hover_tooltips

    def track_install(host, *args, **kwargs):
        install(host, *args, **kwargs)
        calls.append(id(host))

    mp.setattr(tips, "batch_install_hover_tooltips", track_install)
    fake_page = FakePage()
    w0 = OpenAIChatToolWindow(fake_page)
    probe = QWidget(w0)
    probe.hide()
    tips.set_initial_hover_text(probe, "启动提示")
    installed_early = bool(calls) or id(probe) in tips._filters
    already_ready = w0.backend.tool_resources is not None
    resources_ready = []
    w0.backend.tool_resources_ready.connect(lambda: resources_ready.append(time.perf_counter()))
    shown_at = time.perf_counter()
    tm.add_window(w0)
    tm.show()
    _drain(2500)
    assert w0._current_session_id, "预热窗口会话未初始化"
    installed = id(probe) in tips._filters
    probe.deleteLater()
    yield {
        "tm": tm,
        "w0": w0,
        "stages": stages,
        "detail": detail,
        "startup": dict(stages[id(w0)]),
        "shown_at": shown_at,
        "resources_ready": tuple(resources_ready),
        "already_ready": already_ready,
        "tooltip_calls": calls,
        "tooltip_early": installed_early,
        "tooltip_installed": installed,
    }

    # 在 QApplication 仍存活时释放窗口和动画计时器，避免退出时跨 Qt 析构。
    try:
        tm.cleanup()
    finally:
        tm.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        logger.remove(sink_id)
        mp.undo()


# ── 测试 1b：workdir 早期就绪（固定 500ms 延迟的回归门）─────────────────────


def test_workdir_ready_without_fixed_delay(tab_env):
    """工作目录同步发生在首次显示。复用同一窗口新建会话时目录必须仍就绪。"""
    win = tab_env["w0"]
    ready_at = tab_env["resources_ready"]
    done_at = tab_env["startup"]["workdir_ready_at"]
    assert done_at - tab_env["shown_at"] < 2, "2s 内首次工作目录同步未完成"
    assert ready_at or tab_env["already_ready"], "工具资源初始未就绪且未收到就绪通知"
    if ready_at:
        gap_ms = (done_at - ready_at[0]) * 1000
        assert gap_ms < 400, f"工具就绪后等待了 {gap_ms:.0f}ms 才同步工作目录"
    assert _workdir_ready(win)
    previous = win._current_session_id
    assert tab_env["tm"].spawn_tab(win, new_session=True) is win
    assert win._current_session_id != previous and _workdir_ready(win)


# ── 测试 1：性能基线 ───────────────────────────────────────────────────────


def test_style_counter_counts_inherited_calls_once(tab_env):
    """标签样式写入只算一次，防止同时拦截自身、父类和祖先类。"""
    from PyQt5.QtWidgets import QFrame, QLabel, QPushButton

    for cls in (QWidget, QFrame, QLabel, QPushButton):
        widget = cls()
        before = _ss_counter["sync"]
        _ss_counter["on"] = True
        try:
            widget.setStyleSheet("color: red")
        finally:
            _ss_counter["on"] = False
        assert _ss_counter["sync"] == before + 1 and widget.styleSheet() == "color: red"


def test_new_tab_performance_baseline(tab_env, tmp_path):
    """新建标签页全链耗时基线：N 轮，输出中位数/最大值/明细，写 JSON 基线文件"""
    tm, w0 = tab_env["tm"], tab_env["w0"]

    rounds = []
    peak_calls = {}
    for _ in range(N_ROUNDS):
        _drain(200)  # 等待上一轮的异步任务落地，避免挤进本轮计时
        rounds.append(_spawn_and_measure(tm, w0, tab_env["stages"], tab_env["detail"]))
        for key, count in _ss_frames.items():
            peak_calls[key] = max(peak_calls.get(key, 0), count)

    totals = [r["total_ms"] for r in rounds]
    chains = [r["async_chain_ms"] for r in rounds]
    sync = [r["sync_ms"] for r in rounds]
    summary = {
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "n_rounds": N_ROUNDS,
        "startup": {key: value for key, value in tab_env["startup"].items() if key.endswith("_ms")},
        "total_ms": {
            "p25": round(_p25(totals), 1),
            "median": round(statistics.median(totals), 1),
            "max": round(max(totals), 1),
            "min": round(min(totals), 1),
        },
        "async_chain_ms": {
            "p25": round(_p25(chains), 1),
            "median": round(statistics.median(chains), 1),
            "max": round(max(chains), 1),
        },
        "sync_ms": {"p25": round(_p25(sync), 1), "median": round(statistics.median(sync), 1)},
        "window_init_ms": {"median": _median_safe([r["window_init_ms"] for r in rounds])},
        "create_session_ms": {"median": _median_safe([r["create_session_ms"] for r in rounds])},
        "welcome_render_ms": {"median": _median_safe([r["welcome_render_ms"] for r in rounds])},
        "workdir_sync_ms": {"median": _median_safe([r["workdir_sync_ms"] for r in rounds])},
        "setstylesheet_sync": {"median": round(statistics.median([r["setstylesheet_sync"] for r in rounds]), 1)},
        "rounds": rounds,
    }

    output = tmp_path / "new_tab_baseline.json"
    output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n===== 新建标签页基线 =====")
    for r in rounds:
        print(
            f"  total={r['total_ms']:>7.1f}ms  chain={r['async_chain_ms']:>6.1f}  sync={r['sync_ms']:>5.1f}"
            f"  init={r['window_init_ms']}"
            f"  session={r['create_session_ms']:>5.1f}  welcome={r['welcome_render_ms']}"
            f"  workdir={r['workdir_sync_ms']}"
        )
    print(
        f"  中位数: sync={summary['sync_ms']['median']}ms  async_chain={summary['async_chain_ms']['median']}ms"
        f"  total={summary['total_ms']['median']}ms (max {summary['total_ms']['max']}ms)"
    )
    median_round = sorted(rounds, key=lambda row: row["total_ms"])[len(rounds) // 2]
    print(f"  create_session 子段（中位轮）: {median_round['create_session_detail']}")
    print(f"  基线 JSON → {output}")

    # 防呆上限：同步段样式调用暴涨检测
    ss_med = summary["setstylesheet_sync"]["median"]
    print(f"  setStyleSheet(同步段中位) = {ss_med}")
    assert ss_med <= 500, f"同步段 setStyleSheet {ss_med} 次，异常暴涨"

    # 批2 验证门：重复刷新链 ≤2 次/项（按来源帧统计）
    for (fn, func), n in sorted(peak_calls.items()):
        if n >= 2:
            print(f"  [frames] {fn}:{func} = {n}")
    assert peak_calls.get(("coding_plan_ring.py", "_apply_sheet"), 0) <= 2, "ring 容器样式重复 set"
    assert peak_calls.get(("coding_plan_ring.py", "_build_ui"), 0) == 0, "ring 循环内逐 QLabel set 回归"
    assert peak_calls.get(("branch_chip.py", "_apply_style"), 0) <= 2, "branch chip 样式重复刷"
    assert peak_calls.get(("main_widget.py", "_refresh_project_branch_style"), 0) <= 6, "项目分支样式重复刷（>6）"

    # 防呆上限（非优化目标）：单轮 20s 哨兵内完成；窗口/会话真实创建
    assert all(r["session_id"] for r in rounds)
    assert len({r["session_id"] for r in rounds}) == N_ROUNDS
    assert all(r["total_ms"] >= r["sync_ms"] for r in rounds)
    assert all(r["window_init_ms"] is None and r["add_window_ms"] is None for r in rounds)
    assert summary["total_ms"]["median"] < 5000, f"中位数 {summary['total_ms']['median']}ms 异常偏离基线量级"


# ── 测试 2：新建后 UI 元素存在且可用（重构安全网）───────────────────────────


def test_new_tab_ui_elements_present(tab_env):
    """初建时延迟安装提示，新建会话时复用工具栏，输入框和懒创建卡片仍可用。"""
    tm, w0 = tab_env["tm"], tab_env["w0"]
    assert not tab_env["tooltip_early"], "构造阶段同步安装了提示"
    assert tab_env["tooltip_installed"], "延迟补装未覆盖原有提示文本"
    calls = tab_env["tooltip_calls"]
    assert calls.count(id(w0)) == 1
    previous = w0._current_session_id
    win = tm.spawn_tab(w0, new_session=True)
    assert win is w0 and win._current_session_id != previous
    assert win.backend.selected_session_id == win._current_session_id
    assert _wait_new_tab_ready(win, 5), "5s 内欢迎卡片和工作目录未就绪"

    # 输入框：SendableTextEdit，可用且能输入
    input_area = win.input_area
    assert input_area is not None and input_area.isEnabled()
    input_area.setPlainText("基线探针输入")
    assert input_area.toPlainText() == "基线探针输入"
    input_area.clear()

    # 消息列表：chat_layout 存在且已挂 welcome 卡片（新会话欢迎页）
    assert hasattr(win, "chat_layout") and win.chat_layout is not None
    assert win.chat_layout.count() >= 1, "新会话消息区为空（welcome 卡片未挂载）"

    # 标题栏：标题输入框已重置为「新对话」
    assert win.title_edit is not None
    assert win.title_edit.text() == "新对话"

    # 会话归属：新会话已创建
    assert win._current_session_id

    # 批1：两懒创建卡在真实窗口上 ensure 链可用（构造/接线/注册不抛）
    win._ensure_tool_control_card()
    win._ensure_question_floating_widget()
    assert win._tool_control_card is not None
    assert win._question_floating_widget is not None

    _drain(400)
    assert calls.count(id(win)) == 1, "复用窗口重复执行了全量提示安装"


# ── 测试 3：双标签页上下文互相独立（重构安全网）─────────────────────────────


def test_hidden_welcome_pauses_and_reuses_native_viewer(tab_env, qtbot):
    from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
    from plugins.qt_frontend.widgets.message_card import _EmptyWelcomeViewer

    tm = tab_env["tm"]
    view = tm.spawn_tab(tab_env["w0"], new_session=True)
    assert _wait_new_tab_ready(view)
    card = view._get_or_create_welcome_card()
    editor = view.findChild(SendableTextEdit)
    qtbot.waitUntil(lambda: isinstance(card.viewer, _EmptyWelcomeViewer))
    original = card.viewer
    # 单窗口模式下直接隐藏宿主，活动条索引已不再对应窗口。
    tm.hide()
    try:
        assert not editor._placeholder_tip_timer.isActive()
        assert not original._icon._timer.isActive()
        view._notify_history_data_changed(broadcast=False)
    finally:
        tm.show()
    qtbot.waitUntil(lambda: original._icon.isVisible() and editor._placeholder_tip_timer.isActive())
    assert card.viewer is original


def test_two_tabs_context_independence(tab_env, qtbot, tmp_path):
    """单窗口只登记一个视图。另建独立组件验证窗口级设置不会互相广播。"""
    from plugins.foundation.utils import app_state
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    tm, win_b = tab_env["tm"], tab_env["w0"]
    assert tm.spawn_tab(win_b, new_session=True) is win_b
    page = FakePage()
    qtbot.addWidget(page)
    win_a = OpenAIChatToolWindow(page)
    qtbot.addWidget(win_a)
    win_a.show()
    assert _wait_new_tab_ready(win_a) and _wait_new_tab_ready(win_b)
    assert tm._single_view() is win_b and win_a is not win_b

    def snapshot(win):
        return (
            win._current_project,
            win.backend.current_project,
            win._current_provider_name,
            win._current_model_name,
            dict(win._current_workdir),
            win.backend.tool_resources.get_workdir(),
            dict(win._tool_permission_controller.get_toggles()),
            win._current_session_id,
        )

    initial_b = snapshot(win_b)
    ctrl_a = win_a._tool_permission_controller
    ctrl_b = win_b._tool_permission_controller
    assert ctrl_a is not ctrl_b
    enabled_b = ctrl_b.get_toggles()
    enabled = [tool for tool, on in ctrl_a.get_toggles().items() if on and enabled_b.get(tool)]
    assert enabled, "找不到可验证隔离的已开启工具"
    target = enabled[0]
    project = "PerfIsolationA"
    origin = app_state.get("current_project", win_b._current_project)
    try:
        # 历史弹窗可选；项目入口直接同步当前会话和工具执行目录。
        old_sid = win_a._current_session_id
        win_a._current_workdir[project] = str(tmp_path)
        win_a._on_project_selected(project)
        win_a._current_provider_name = "prov-isolation-A"
        win_a._current_model_name = "model-isolation-A"
        ctrl_a.set_user_toggle(target, False)
        _drain(300)

        assert win_a._current_project == win_a.backend.current_project == project
        assert win_a._current_session_id and win_a._current_session_id != old_sid
        assert win_a._current_session_id != win_b._current_session_id
        assert (win_a._current_provider_name, win_a._current_model_name) == ("prov-isolation-A", "model-isolation-A")
        assert win_a._current_workdir[project] == win_a.backend.tool_resources.get_workdir() == str(tmp_path)
        assert not ctrl_a.get_toggles()[target] and ctrl_b.get_toggles()[target]
        assert snapshot(win_b) == initial_b

        changed_a = snapshot(win_a)
        assert tm.spawn_tab(win_b, new_session=True) is win_b
        assert win_b._current_session_id != initial_b[-1]
        assert snapshot(win_a) == changed_a
    finally:
        ctrl_a.set_user_toggle(target, True)
        app_state.set("current_project", origin)


def test_single_view_restores_two_sessions(tab_env, tmp_path, monkeypatch):
    """经实际项目入口、新建和历史绑定，往返验证两个会话的项目、目录、模型和消息。"""
    from plugins.foundation.utils import app_state

    tm, view = tab_env["tm"], tab_env["w0"]
    original = view._current_project
    configs = {k: {"provider_name": k, "模型名称": f"model-{k}"} for k in ("project-A", "project-B")}
    monkeypatch.setattr(view, "_valid_configs", configs)
    monkeypatch.setattr(view, "_load_model_configs", lambda *args, **kwargs: None)
    monkeypatch.setattr(view, "_update_balance_display", lambda: None)
    monkeypatch.setattr(view.cfg, "set", lambda *args, **kwargs: None)
    provider, model = view._current_provider_name, view._current_model_name
    ids = {}
    try:
        for project, config in configs.items():
            root = tmp_path / project
            root.mkdir()
            monkeypatch.setitem(view._current_workdir, project, str(root))
            assert tm.spawn_tab(view, new_session=True, project=project) is view
            session = view.session_manager.get_current_session()
            sid = ids[project] = session.session_id
            assert sid and sid == view._current_session_id == view.backend.selected_session_id
            view.backend.edit_session(session, "location", project=project, workdir=str(root))
            view.backend.edit_session(session, "replace_messages", messages=[{"role": "user", "content": project}])
            view._on_model_selected_from_popup(project, config["模型名称"])
            view.history_manager.flush()
            assert view.history_manager.get_session_by_session_id(sid)
        assert len(set(ids.values())) == 2

        for project, sid in ids.items():
            assert tm.spawn_tab(view, session_record={"session_id": sid}) is view
            assert tm._windows == [view]
            current = view.session_manager.get_current_session()
            assert current.session_id == view._current_session_id == view.backend.selected_session_id == sid
            assert view._current_project == view.backend.current_project == project
            assert view._get_current_workdir() == view.backend.tool_resources.get_workdir() == str(tmp_path / project)
            assert (view._current_provider_name, view._current_model_name) == (project, configs[project]["模型名称"])
            assert [m["content"] for m in current.messages if m["role"] == "user"] == [project]
    finally:
        view._current_provider_name, view._current_model_name = provider, model
        tm.spawn_tab(view, new_session=True, project=original)
        app_state.set("current_project", original)
        for sid in ids.values():
            view.history_manager.delete_history_by_id(sid, missing_ok=True)


def test_tree_refresh_debounce_under_spawn_burst(tab_env, monkeypatch):
    """批2：连续 spawn 5 tab → refresh_workspace_tree 执行 ≤2 次（250ms 防抖）"""
    tm, w0 = tab_env["tm"], tab_env["w0"]
    panel = tm._tab_panel
    monkeypatch.setattr(panel, "current_mode", lambda: "tree", raising=False)
    counter = {"n": 0}
    monkeypatch.setattr(panel, "refresh_tree", lambda: counter.__setitem__("n", counter["n"] + 1), raising=False)

    for _ in range(5):
        win = tm.spawn_tab(w0, new_session=True)
        assert win is not None, "spawn 失败"
        _drain(30)  # 连续节奏（间隔 <250ms 防抖窗口），模拟用户连点新建
    burst = counter["n"]
    _drain(400)  # 防抖到期补刷（最终一致）
    total = counter["n"]
    assert burst <= 2, f"突发期 refresh_tree 执行 {burst} 次（>2，防抖失效）"
    assert total <= burst + 1, f"防抖到期补刷异常：total={total} burst={burst}"
