"""验证桌面主窗口的实际继承链、消息加载和团队操作。"""

import ast
import inspect
import re
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from plugins.qt_frontend import dependencies, window_registry
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from tests.main_window_source import method_module, method_node, window_classes


@cache
def _get_target_class() -> ast.ClassDef:
    tree = ast.parse(inspect.getsource(OpenAIChatToolWindow))
    return next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == OpenAIChatToolWindow.__name__
    )


class TestModuleImport:
    """验证 OpenAIChatToolWindow 类可被导入"""

    def test_class_is_importable(self):
        """main_widget 模块可导入，OpenAIChatToolWindow 类存在且名字正确"""
        assert OpenAIChatToolWindow.__name__ == "OpenAIChatToolWindow"

    def test_inherits_from_tool_window(self):
        """OpenAIChatToolWindow 继承自 ToolWindow"""
        from plugins.qt_frontend.main_widget import ToolWindow

        assert issubclass(OpenAIChatToolWindow, ToolWindow)

    def test_has_name_class_attribute(self):
        """类有 name 属性（窗口标题）"""
        assert hasattr(OpenAIChatToolWindow, "name")
        assert isinstance(OpenAIChatToolWindow.name, str)

    def test_has_icon_class_attribute(self):
        """类有 icon 属性"""
        assert hasattr(OpenAIChatToolWindow, "icon")


# ═══════════════════════════════════════════════════════════════
# 2. AST 静态检查（无 QApplication 依赖）
# ═══════════════════════════════════════════════════════════════


class TestClassStructure:
    """调用方只能通过真实窗口接触方法，未挂入窗口的同名混入不能让断言通过。"""

    @pytest.mark.parametrize(
        "name",
        [
            "setup_ui",
            "_handle_team_load",
            "_handle_team_save",
            "_handle_team_join",
            "_handle_team_leave",
            "_handle_team_templates",
            "_load_all_ui_plugins",
            "_load_message_batch",
            "_safe_duplicate_window",
            "_update_node_preview",
            "_do_join_team",
            "_render_message_to_card",
            "_on_agent_changed",
        ],
    )
    def test_instance_method(self, name):
        assert inspect.isfunction(inspect.getattr_static(OpenAIChatToolWindow, name))
        assert method_node(name).name == name

    @pytest.mark.parametrize(
        ("name", "extra"),
        [
            ("setup_ui", ()),
            ("_handle_team_load", ("name",)),
            ("_handle_team_save", ("name",)),
            ("_handle_team_join", ("agent_name",)),
            ("_load_message_batch", ("initial",)),
            ("_safe_duplicate_window", ("branch",)),
            ("_do_join_team", ("agent_name",)),
            ("_render_message_to_card", ("batches", "insert_at_top", "batch_offset", "anchor_layout_index")),
        ],
    )
    def test_method_signature(self, name, extra):
        signature = inspect.signature(getattr(OpenAIChatToolWindow, name))
        positional = tuple(
            arg.name for arg in signature.parameters.values() if arg.kind == inspect.Parameter.POSITIONAL_OR_KEYWORD
        )
        assert positional == ("self", *extra)
        signature.bind(object(), *extra)

    def test_class_has_static_methods(self):
        for name in ("_count_user_messages", "_contains_user_text"):
            assert isinstance(inspect.getattr_static(OpenAIChatToolWindow, name), staticmethod)
        assert any("_encode_image_attachments_to_multimodal" in vars(cls) for cls in window_classes()[1:])
        assert callable(OpenAIChatToolWindow._encode_image_attachments_to_multimodal)

    def test_class_has_classmethod(self):
        assert isinstance(inspect.getattr_static(OpenAIChatToolWindow, "_execute_batched_theme_refresh"), classmethod)
        assert OpenAIChatToolWindow._execute_batched_theme_refresh.__self__ is OpenAIChatToolWindow

    def test_no_self_in_class_and_static_methods(self):
        """主题刷新曾误用 self 导致切换中断，混入中的静态及类方法也必须检查。"""
        offenders = []
        for cls in window_classes():
            for name, descriptor in vars(cls).items():
                if isinstance(descriptor, (classmethod, staticmethod)):
                    for node in ast.walk(method_node(name)):
                        if isinstance(node, ast.Name) and node.id == "self":
                            offenders.append(f"{cls.__name__}.{name}@{node.lineno}")
        assert not offenders


class TestInstanceAttributes:
    @pytest.mark.parametrize(
        ("attr", "value"),
        [
            ("_is_streaming", "False"),
            ("_ai_state", "'idle'"),
            ("_card_manager", "CardManager.get_instance()"),
        ],
    )
    def test_initial_assignment(self, attr, value):
        assert any(
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and ast.unparse(node.targets[0]) == f"self.{attr}"
            and ast.unparse(node.value) == value
            for node in ast.walk(method_node("__init__"))
        )


class TestSignals:
    """验证所有 pyqtSignal 类属性存在"""

    # 用量由进程级 UsageService 广播，不应为每个窗口重复建立结果信号。
    _EXPECTED_SIGNALS = {
        "insertResponse",
        "createResponse",
        "contextActionRequested",
        "_interrupt_complete",
        "toolStartUiSyncRequested",
        "ai_state_changed",
        "_models_dev_ready",
        "_tool_registry_changed",
        "_branch_ready",
        "_ctx_usage_ready",
        "_reload_ctx_ready",
        "_history_load_ready",
        "_deferred_send_ready",
        "_action_enqueued",
        "_team_spawn_now",
        "_team_leave_now",
        "_providers_ready",
    }

    def test_all_signals_defined_in_ast(self):
        """类中声明的信号应与调用方预期完全一致。"""
        cls = _get_target_class()
        signal_names = {
            stmt.targets[0].id
            for stmt in cls.body
            if isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and isinstance(stmt.value, ast.Call)
            and ast.unparse(stmt.value.func).split(".")[-1] == "pyqtSignal"
        }
        # 按字母序对比，确保可读性
        missing = self._EXPECTED_SIGNALS - signal_names
        extra = signal_names - self._EXPECTED_SIGNALS
        assert not missing, f"缺少信号: {sorted(missing)}"
        assert not extra, f"多余的信号定义（_EXPECTED_SIGNALS 需更新）: {sorted(extra)}"

    def test_all_signals_accessible_as_class_attribute(self):
        """运行时：所有信号均可通过类属性访问"""
        for sig in sorted(self._EXPECTED_SIGNALS):
            assert hasattr(OpenAIChatToolWindow, sig), f"OpenAIChatToolWindow 缺少信号: {sig}"


# ═══════════════════════════════════════════════════════════════
# 2c. 类常量验证
# ═══════════════════════════════════════════════════════════════


class TestConstants:
    """验证类级别的常量和关键实例属性"""

    def test_template_join_delay_constant_exists(self):
        """_TEMPLATE_JOIN_DELAY_MS 类常量存在（team 模板延迟）"""
        delay = next(
            stmt.value
            for stmt in _get_target_class().body
            if isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.target.id == "_TEMPLATE_JOIN_DELAY_MS"
        )
        assert isinstance(delay, ast.Constant)
        assert isinstance(delay.value, int) and delay.value > 0
        assert delay.value == OpenAIChatToolWindow._TEMPLATE_JOIN_DELAY_MS

    def test_system_card_ids_constant_exists(self):
        cards = OpenAIChatToolWindow._BASE_SYSTEM_CARD_IDS
        assert isinstance(cards, tuple) and "model_config" in cards
        assert any(
            isinstance(stmt, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "_BASE_SYSTEM_CARD_IDS" for target in stmt.targets)
            and isinstance(stmt.value, ast.Tuple)
            and any(isinstance(item, ast.Constant) and item.value == "model_config" for item in stmt.value.elts)
            for stmt in _get_target_class().body
        )

    def test_class_has_name_and_icon(self):
        """类属性 name 和 icon 存在且为字符串"""
        assert hasattr(OpenAIChatToolWindow, "name")
        assert isinstance(OpenAIChatToolWindow.name, str)
        assert hasattr(OpenAIChatToolWindow, "icon")

    def test_class_has_instances_list(self):
        """窗口实例登记表已外提到 window_registry.window_instances（类级列表）"""
        assert isinstance(window_registry.window_instances, list)

    def test_class_has_session_manager_class_attr(self):
        """session_manager 类属性存在（延迟初始化）"""
        assert hasattr(OpenAIChatToolWindow, "session_manager")

    def test_class_has_history_manager_class_attr(self):
        """history_manager 类属性存在（延迟初始化）"""
        assert hasattr(OpenAIChatToolWindow, "history_manager")


# ═══════════════════════════════════════════════════════════════
# 2d. 模块级别元素
# ═══════════════════════════════════════════════════════════════


class TestModuleLevel:
    """验证模块级别的函数和辅助类"""

    def test_cleanup_function_exists(self):
        """模块级 _cleanup_global_lru_caches 函数存在"""
        import plugins.qt_frontend.main_widget as mw

        assert hasattr(mw, "_cleanup_global_lru_caches")
        assert callable(mw._cleanup_global_lru_caches)

    def test_compact_heap_function_exists(self):
        from plugins.foundation.infra.memory_governor import _compact_process_heap_after_cleanup

        assert callable(_compact_process_heap_after_cleanup)

    def test_branch_detect_logic_migrated_to_plugin(self, monkeypatch):
        """分支检测辅助类已随工作树插件化迁入 plugins/worktree-manager（smoke 改查新归属）"""
        import importlib

        plugin_ui = Path(__file__).resolve().parents[2] / "plugins" / "worktree-manager" / "ui"
        monkeypatch.syspath_prepend(str(plugin_ui))
        bc = importlib.import_module("branch_chip")

        assert hasattr(bc, "_BranchDetectSignals") or hasattr(bc, "BranchDetectSignals")
        task_cls = getattr(bc, "_BranchDetectTask", None) or bc.BranchDetectTask
        assert hasattr(task_cls, "run") or hasattr(task_cls, "run_impl"), "_BranchDetectTask 应有 run 方法"


# ═══════════════════════════════════════════════════════════════
# 3. 团队命令和窗口操作
# ═══════════════════════════════════════════════════════════════


class TestTeamCommands:
    @pytest.fixture
    def host(self, monkeypatch):
        from plugins.qt_frontend.qt.info_bar import InfoBar
        from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

        window = MagicMock(_current_session_id="member", _team_run_id="run")
        window.backend.agent_manager.list_agents.return_value = [SimpleNamespace(name="worker", mode="subagent")]
        window.session_manager.get_current_session.return_value = None
        window._get_team_manager.return_value.start_team_run.return_value = "new-run"
        monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: None)
        for level in ("info", "warning", "error", "success"):
            monkeypatch.setattr(InfoBar, level, getattr(window.notice, level))
        from plugins.session_backend.services import team_templates
        manager = window._get_team_manager.return_value
        manager.is_team_member.return_value = True
        manager.get_member_run_id.return_value = "run"
        server = SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="member"),
                                 _ui_session_id="member", owns_session=lambda _: True, _ui_agent="worker")
        monkeypatch.setattr(team_templates, "teams", lambda: manager)
        monkeypatch.setattr(team_templates, "templates", window.templates)
        def template_command(action, settled, sid="", name=""):
            try:
                result = team_templates.template_action(server, action, sid, name)
            except Exception as error:
                settled(None, error)
            else:
                settled(result, None)
        from tests.core._team_window import bind_template_commands
        window._current_project = "demo"
        manager.resolve_run_id_for_project.return_value = "run"
        manager.get_project_for_run_id.return_value = "demo"
        bind_template_commands(monkeypatch, window, manager)
        load = window.backend.team_template_action
        window.backend.team_template_action = lambda action, settled, **kw: (
            load(action, settled, **kw) if settled is None else template_command(action, settled, **kw)
        )
        return window

    def test_handle_team_join_uses_info_bar_for_errors(self, host):
        host.backend.agent_manager = None
        host._do_join_team = OpenAIChatToolWindow._do_join_team.__get__(host)
        OpenAIChatToolWindow._handle_team_join(host, "worker")
        host.notice.error.assert_called_once()
        host._on_agent_changed.assert_not_called()

    @pytest.mark.parametrize("join", [OpenAIChatToolWindow._handle_team_join, OpenAIChatToolWindow._do_join_team])
    def test_unknown_agent_warns_before_switching(self, host, join):
        host._do_join_team = OpenAIChatToolWindow._do_join_team.__get__(host)
        join(host, "missing")
        host.notice.warning.assert_called_once()
        assert "missing" in host.notice.warning.call_args.args[1]
        host._on_agent_changed.assert_not_called()
        host._get_team_manager.return_value.join_team.assert_not_called()

    def test_handle_team_join_resolves_agents_once_and_registers_member(self, host):
        host._do_join_team = OpenAIChatToolWindow._do_join_team.__get__(host)
        OpenAIChatToolWindow._handle_team_join(host, "worker")
        host.backend.agent_manager.list_agents.assert_called_once_with(include_hidden=False)
        host._on_agent_changed.assert_called_once_with("worker")
        registered = host._get_team_manager.return_value.join_team
        registered.assert_called_once()
        assert registered.call_args.kwargs["window_id"] == "member"
        assert registered.call_args.kwargs["agent_name"] == "worker"
        host.notice.success.assert_called_once()
        host.notice.error.assert_not_called()
        host.notice.warning.assert_not_called()

    def test_stop_settles_each_tracked_or_running_mail_once_for_the_requested_session(self, host):
        current, other = {"mail": {"id": "a"}}, {"mail": {"id": "b"}}
        host._team_mail_ctx = {"member": current, "other": other}
        host._team_processing_sessions = {"member", "other"}
        host._team_injected_by_session = {"member": [current, other, other], "other": [other]}
        host._get_team_manager.return_value.get_running_tasks.return_value = [
            current["mail"], other["mail"], {"id": "c"}, {"id": "c"}
        ]
        OpenAIChatToolWindow._sync_team_mail_on_stop(host, "member")
        assert host._finalize_single_team_mail.call_args_list == [
            call({"id": key}, done_result="用户手动停止", member_id="member") for key in ("a", "b", "c")
        ]
        assert host._team_mail_ctx == {"other": other}
        assert host._team_processing_sessions == {"other"}
        assert host._team_injected_by_session == {"member": [], "other": [other]}

    @pytest.mark.parametrize("event", ["finished", "stop", "rollback"])
    def test_settling_mail_cannot_unlock_a_new_delivery(self, host, event):
        current, replacement = {"mail": {"id": "a"}}, {"mail": {"id": "b"}}
        host._team_mail_ctx = {"member": current}
        host._team_processing_sessions = {"member"}
        manager = host._get_team_manager.return_value
        manager.get_running_tasks.return_value = [replacement["mail"]]

        def deliver_next(*args, **kwargs):
            host._team_mail_ctx["member"] = replacement
            host._team_processing_sessions.add("member")
            return True

        manager.mark_mail_pending.side_effect = deliver_next
        host._finalize_single_team_mail.side_effect = deliver_next
        handler = {
            "finished": OpenAIChatToolWindow._on_task_stream_finished,
            "stop": OpenAIChatToolWindow._sync_team_mail_on_stop,
            "rollback": OpenAIChatToolWindow._rollback_team_mail_processing,
        }[event]
        handler(host, "member")
        assert host._team_mail_ctx.get("member") is replacement
        assert host._team_processing_sessions == {"member"}
        if event != "rollback":
            host._finalize_single_team_mail.assert_called_once()

    def test_handle_team_leave_does_not_manage_mail_watcher(self, host, monkeypatch):
        module = method_module("_handle_team_leave")
        monkeypatch.setattr(
            module, "base_settings", lambda: SimpleNamespace(llm_primary_agent=SimpleNamespace(value="build"))
        )
        events = Mock()
        host._stop_team_watcher = events.stop
        host._get_team_manager.return_value.leave_team = events.leave
        OpenAIChatToolWindow._handle_team_leave(host, silent=True)
        assert events.mock_calls == [call.leave("member", save_now=True)]
        assert host._team_run_id == ""

    def test_handle_team_templates_lists_available(self, host):
        service = host.templates.return_value
        service.list_templates.return_value = []
        OpenAIChatToolWindow._handle_team_templates(host)
        service.list_templates.assert_called_once_with()
        host.notice.info.assert_called_once()

    @pytest.mark.parametrize("roles", [("worker",), ("worker", "worker", "reviewer")])
    def test_save_counts_active_members_and_saves_distinct_roles(self, host, roles):
        manager = host._get_team_manager.return_value
        manager.get_members.return_value = [{"agent_name": name} for name in roles]
        manager.get_template_for_run_id.return_value = {}
        OpenAIChatToolWindow._handle_team_save(host, "group")
        manager.get_members.assert_called_once_with(run_id="run")
        host.templates.return_value.save.assert_called_once()
        template = host.templates.return_value.save.call_args.args[0]
        assert template.template_name == "group"
        assert [agent.agent_name for agent in template.agents] == list(dict.fromkeys(roles))
        assert f"{len(roles)} 个活跃窗口" in template.description
        assert f"去重 {len(set(roles))} 个角色" in template.description
        host.notice.success.assert_called_once()

    @pytest.mark.parametrize("confirmed", [False, True])
    def test_load_template_waits_for_confirmed_signal(self, host, monkeypatch, confirmed):
        from plugins.qt_frontend.widgets import common_dialogs

        template = host.templates.return_value.load.return_value
        template.validate_agent_names.return_value = []
        template.agents = [SimpleNamespace(agent_name="worker", description="")]
        template.template_name = "group"
        dialog = Mock()
        monkeypatch.setattr(common_dialogs, "ConfirmDialog", dialog)
        prompt = dialog.return_value
        if confirmed:
            prompt.exec_.side_effect = lambda: prompt.confirmed.connect.call_args.args[0]()

        OpenAIChatToolWindow._handle_team_load(host, "group")

        checks = 2 if confirmed else 1
        assert host.templates.return_value.load.call_args_list == [call("group")] * checks
        assert template.validate_agent_names.call_args_list == [call(["worker"])] * checks
        dialog.assert_called_once()
        prompt.confirmed.connect.assert_called_once()
        prompt.exec_.assert_called_once_with()
        manager = host._get_team_manager.return_value
        if not confirmed:
            manager.start_team_run.assert_not_called()
            host._spawn_team_members.assert_not_called()
            return
        manager.start_team_run.assert_called_once_with(force=True)
        host.backend.create_team_member.assert_called_once()
        attempt = host.backend.create_team_member.call_args
        assert attempt.args == ("worker",)
        assert attempt.kwargs["run_id"] == "new-run" and attempt.kwargs["team_label"] == "group"

    def test_preconfirmed_team_cannot_load_changed_roles(self, host):
        template = host.templates.return_value.load.return_value
        template.validate_agent_names.return_value = []
        template.agents = [SimpleNamespace(agent_name="worker")]
        with pytest.raises(ValueError, match="团队成员已变更"):
            OpenAIChatToolWindow._handle_team_load(host, "group", confirmed_roles=("other",))
        host._get_team_manager.return_value.start_team_run.assert_not_called()
        host._spawn_team_members.assert_not_called()

    def test_template_members_created_as_sessions_without_timer(self):
        source = ast.unparse(method_node("_spawn_team_members"))
        assert "_create_team_member_session" in source
        assert not re.search(r"\b300\b", source)


class TestMethodSourceLogic:
    def test_setup_ui_creates_chat_scroll_area(self):
        """setup_ui 方法中应创建 chat_scroll_area"""
        method = method_node("setup_ui")
        func_src = ast.unparse(method)
        assert "chat_scroll_area" in func_src.lower() or "scroll_area" in func_src.lower()

    def test_setup_ui_reuses_card_manager(self):
        method = method_node("setup_ui")
        assert "CardManager(" not in ast.unparse(method)

    @pytest.mark.parametrize("initial", [True, False])
    def test_load_message_batch_uses_initial_flag(self, initial):
        host = MagicMock(
            _visible_batch_start=1,
            _visible_batch_end=2,
            _message_batch=["old", "visible", "new"],
            _pending_lazy_cards=[],
            _lazy_batch_timer_active=False,
        )
        host.session_manager.get_current_session.return_value.session_id = "current"
        host._first_paint_batch_count.return_value = 0
        during_render = []
        host._render_message_to_card.side_effect = lambda *a, **kw: during_render.append(host._suspend_auto_scroll)
        OpenAIChatToolWindow._load_message_batch(host, initial)
        host._render_message_to_card.assert_called_once_with(["visible"], batch_offset=1)
        assert during_render == [not initial]
        assert host._suspend_auto_scroll is host._loading_session is False
        assert host._current_session_id == host._displayed_session_id == "current"

    def test_render_exception_releases_scroll_guard(self):
        host = MagicMock(_visible_batch_start=0, _visible_batch_end=1, _message_batch=["visible"])
        host._render_message_to_card.side_effect = RuntimeError("render failed")
        with pytest.raises(RuntimeError, match="render failed"):
            OpenAIChatToolWindow._load_message_batch(host, initial=False)
        assert host._suspend_auto_scroll is False

    def test_safe_duplicate_window_has_error_handling(self, monkeypatch):
        """即使发生 BaseException，也不能传播到 Qt 信号槽。"""
        from plugins.qt_frontend.qt.info_bar import InfoBar

        host = MagicMock()
        host._duplicate_window.side_effect = BaseException("duplicate failed")
        error = Mock()
        monkeypatch.setattr(InfoBar, "error", error)
        OpenAIChatToolWindow._safe_duplicate_window(host)
        host._duplicate_window.assert_called_once_with(branch=False)
        error.assert_called_once()


# ═══════════════════════════════════════════════════════════════
# 4. Mock 构造测试（需要 QApplication）
# ═══════════════════════════════════════════════════════════════


class TestMockedInit:
    """使用隐藏的真实 Qt 窗口，隔离窗口表和在线更新检查。"""

    @pytest.fixture
    def window(self, qapp, monkeypatch):
        from PyQt5.QtCore import QCoreApplication, QEvent

        # Do not hide already-live windows: the team manager uses the same
        # registry to allocate unique window IDs. A session-scoped UI fixture
        # may already own win_01 when this smoke test runs.
        previous = tuple(window_registry.alive_window_instances())
        monkeypatch.setattr(OpenAIChatToolWindow, "_global_auto_update_checked", True)
        window = OpenAIChatToolWindow(MagicMock())
        window._test_existing_windows = previous
        try:
            yield window
        finally:
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
            assert all(existing in window_registry.alive_window_instances() for existing in previous)

    def test_init_does_not_crash_with_full_mocks(self, window):
        existing = window._test_existing_windows
        assert window_registry.alive_window_instances() == [*existing, window]
        assert all(previous._window_id != window._window_id for previous in existing)
        assert not window._is_destroyed

    def test_instances_list_is_a_class_variable(self):
        assert isinstance(window_registry.window_instances, list)

    def test_mock_instance_has_expected_attrs(self, window):
        from plugins.qt_frontend.widgets.cards.card_manager import CardManager

        assert window.chat_scroll_area is not None
        assert window._card_manager is CardManager.get_instance()
        assert hasattr(window, "backend")
        assert hasattr(window, "cfg")
        assert hasattr(window, "_window_id")
        assert hasattr(window, "_is_destroyed")

    def test_virtual_scroll_attributes_exist(self):
        """检查单视图初始化，不构造额外窗口或模拟已移除的窗口列表。"""
        init = method_node("__init__")
        assignments = {n.attr for n in ast.walk(init) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)}
        assert {"_virtual_scroll_buffer", "_visible_batch_start", "_visible_batch_end"} <= assignments


# ─── T5-2R: UI 插件延迟加载 → 共享 Launcher 补挂防回归 ────────────────────────
def test_deferred_ui_plugins_refresh_shared_launcher(monkeypatch):
    """插件分批装载完成后再补挂共享启动器，首帧注册表仍为空。"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    win = MagicMock(_is_destroyed=False, _function_command_handlers={})
    reg = MagicMock()
    reg.get_floating_cards.return_value = {}
    tm = MagicMock()
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: reg)
    monkeypatch.setattr(TabManagerWindow, "get_instance", lambda: tm)
    monkeypatch.setattr(dependencies, "ui_startup", Mock())

    OpenAIChatToolWindow._init_ui_plugins_deferred(win)
    tm._update_shared_launcher.assert_not_called()
    win._load_all_ui_plugins.assert_called_once()
    win._load_all_ui_plugins.call_args.kwargs["on_done"]()
    reg.re_register_all_commands.assert_called_once()
    win._build_plugin_input_buttons.assert_called_once()
    tm._update_shared_launcher.assert_called_once()
