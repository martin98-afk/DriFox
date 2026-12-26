# -*- coding: utf-8 -*-
"""worktree 工具切换请求路由回归测试。

背景缺陷：manage_worktree(create/switch) 的自动切目录经 bridge 投递主线程后，
接收端用「当前活跃窗口」执行切换。用户浏览其他项目页面时，DriFox 的工作树
路径被持久化写入其他项目的 project_workdir 表（跨项目污染）。

修复语义：信号必须携带发起会话 session_id；接收端按会话定位窗口并复用
WorktreeService.switch_to_worktree（host 绑定该窗口）；定位不到窗口则放弃
切换——宁可不切，不能切错。
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

_TOOLS = Path(__file__).resolve().parents[2] / "plugins" / "worktree-manager" / "tools" / "worktree_tools.py"
_UI = Path(__file__).resolve().parents[2] / "plugins" / "worktree-manager" / "ui"


def _load_tools_module():
    """与生产 tool loader 同构：裸模块加载（无 __package__）。"""
    name = "_worktree_tools_under_test"
    spec = importlib.util.spec_from_file_location(name, _TOOLS)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def tools(monkeypatch):
    """加载 tools 模块并替换 bridge 为记录型假桥。"""
    mod = _load_tools_module()
    fake = SimpleNamespace(switchRequested=SimpleNamespace(emit=Mock()), changed=SimpleNamespace(emit=Mock()))
    monkeypatch.setattr(mod, "_load_get_bridge", lambda: (lambda: fake))
    return mod, fake


class TestRequestSwitchCarriesSession:
    def test_emit_has_full_locator(self, tools):
        """_request_switch 必须把 session_id / scope / window_id / project 一起 emit（五参）。"""
        mod, fake = tools
        mod._request_switch("D:/wt", "s-abc")
        fake.switchRequested.emit.assert_called_once_with(os.path.abspath("D:/wt"), "s-abc", "project", "", "")

    def test_emit_session_scope(self, tools):
        """独立工作树模式传 scope=session：接收端据此不写项目库、不广播。"""
        mod, fake = tools
        mod._request_switch("D:/wt", "s-abc", scope="session")
        fake.switchRequested.emit.assert_called_once_with(os.path.abspath("D:/wt"), "s-abc", "session", "", "")

    def test_emit_rejects_unknown_scope(self, tools):
        """非法 scope 白名单回退 project（不让插件传穿透到能力层）。"""
        mod, fake = tools
        mod._request_switch("D:/wt", "s-abc", scope="global")
        fake.switchRequested.emit.assert_called_once_with(os.path.abspath("D:/wt"), "s-abc", "project", "", "")

    def test_emit_carries_window_id(self, tools):
        """window_id 必须透传：会话切过后 session_id 已定位不到窗口（实测缺陷）。"""
        mod, fake = tools
        mod._request_switch("D:/wt", "s-abc", window_id="w-9")
        fake.switchRequested.emit.assert_called_once_with(os.path.abspath("D:/wt"), "s-abc", "project", "w-9", "")

    def test_emit_carries_project(self, tools):
        """发起会话项目必须透传：并发会话下窗口当前项目可能已切走。"""
        mod, fake = tools
        mod._request_switch("D:/wt", "s-abc", window_id="w-9", project="项目B")
        fake.switchRequested.emit.assert_called_once_with(os.path.abspath("D:/wt"), "s-abc", "project", "w-9", "项目B")


class TestActionSwitchCarriesCtxSession:
    @pytest.fixture()
    def repo_with_worktree(self, tmp_path):
        """真 git 主仓库 + 一个登记工作树（行为化跑通 _action_switch 的校验链）。"""
        root = tmp_path / "repo"
        root.mkdir()
        def git(*args):
            subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
        git("init", "-b", "main")
        git("config", "user.email", "t@t")
        git("config", "user.name", "t")
        (root / "a.txt").write_text("x", encoding="utf-8")
        git("add", "a.txt")
        git("commit", "-m", "init")
        wt = tmp_path / "repo-wt"
        git("worktree", "add", "-b", "feat-x", str(wt))
        return root, wt

    def test_switch_passes_session_id(self, tools, repo_with_worktree):
        mod, fake = tools
        root, wt = repo_with_worktree
        ctx = {"workdir": str(root), "session_id": "s-42"}
        result = mod._worktree_manage_impl(ctx, action="switch", path=str(wt))
        assert result.success, getattr(result, "error", "")
        args = fake.switchRequested.emit.call_args[0]
        assert args == (os.path.abspath(str(wt)), "s-42", "project", "", "")

    def test_additional_workspace_routes_create_switch_and_remove(self, tools, repo_with_worktree, tmp_path):
        mod, fake = tools
        fake.workspaceSwitchRequested = Mock()
        root, wt = repo_with_worktree
        main = tmp_path / "docs"
        main.mkdir()
        ctx = dict(workdir=str(main), project="demo", session_id="s", window_id="w", additional_workspaces=[str(root)])
        result = mod._worktree_manage_impl(ctx, action="switch", path=str(wt))
        assert result.success, result.error
        fake.workspaceSwitchRequested.emit.assert_called_once_with("demo", str(root), str(wt), "w", "s")
        result = mod._worktree_manage_impl(
            ctx, action="create", path=str(root), branch_name="test/extra", description="附加仓库"
        )
        assert result.success, result.error
        assert fake.workspaceSwitchRequested.emit.call_args.args[1:3] == (
            str(root), str(root / ".worktrees" / "test-extra")
        )
        fake.switchRequested.emit.assert_not_called()
        ctx["additional_workspaces"] = [str(wt)]
        result = mod._worktree_manage_impl(ctx, action="remove", path=str(wt), force=True)
        assert not result.success and "附加工作区" in result.error
        assert wt.is_dir()

    def test_create_passes_session_id(self, tools, repo_with_worktree):
        mod, fake = tools
        root, _wt = repo_with_worktree
        ctx = {"workdir": str(root), "session_id": "s-7"}
        result = mod._worktree_manage_impl(ctx, action="create", branch_name="t/br", description="测试")
        assert result.success, getattr(result, "error", "")
        args = fake.switchRequested.emit.call_args[0]
        created = root / ".worktrees" / "t-br"
        assert args == (os.path.abspath(str(created)), "s-7", "project", "", "")

    def test_switch_passes_project(self, tools, repo_with_worktree):
        """工具上下文里的会话项目随切换请求透传（接收端按它持久化）。"""
        mod, fake = tools
        root, wt = repo_with_worktree
        ctx = {"workdir": str(root), "session_id": "s-42", "project": "项目B"}
        result = mod._worktree_manage_impl(ctx, action="switch", path=str(wt))
        assert result.success, getattr(result, "error", "")
        args = fake.switchRequested.emit.call_args[0]
        assert args == (os.path.abspath(str(wt)), "s-42", "project", "", "项目B")

    def test_switch_noop_emits_changed(self, tools, repo_with_worktree):
        """已在该工作树时也要通知变更：主线程靠这个时机清分支缓存、校准 chip。

        直接返回会让同一目录内切过分支的旧标签永远得不到修正。
        """
        mod, fake = tools
        _root, wt = repo_with_worktree
        ctx = {"workdir": str(wt), "session_id": "s-1"}
        result = mod._worktree_manage_impl(ctx, action="switch", path=str(wt))
        assert result.success, getattr(result, "error", "")
        fake.changed.emit.assert_called_once()
        fake.switchRequested.emit.assert_not_called()


class TestReceiverRoutesByWindow:
    """主线程接收端：优先按 window_id 定位，回退 session_id，禁止回落活跃窗口。"""

    @pytest.fixture()
    def ui_module(self):
        assert (_UI / "__init__.py").exists()
        if str(_UI) not in sys.path:
            sys.path.insert(0, str(_UI))
        name = "ui_plugin_worktree_manager"
        spec = importlib.util.spec_from_file_location(name, _UI / "__init__.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        # _resolve_tab_manager / _SwitchReceiver 定义在 service 子模块，
        # __init__ 只是转发导入：patch 必须打在 service 模块本体上
        return sys.modules["ui_plugin_worktree_manager.service"]

    def test_window_id_wins_over_session(self, ui_module, monkeypatch):
        """window_id 命中时即使 session 已变也能切对窗口（实测缺陷根因）。"""
        win1 = SimpleNamespace(_window_id="w1", _current_session_id="s1", _is_destroyed=False)
        win2 = SimpleNamespace(_window_id="w2", _current_session_id="s-new", _is_destroyed=False)
        tm = SimpleNamespace(_windows=[win1, win2])
        monkeypatch.setattr(ui_module, "_resolve_tab_manager", lambda: tm)
        svc = Mock()
        ui_module._SwitchReceiver(svc).on_switch_requested("D:/wt", "s-gone", "session", "w1")
        svc.switch_to_worktree.assert_called_once_with(win1, "D:/wt", scope="session", session_id="s-gone")

    def test_falls_back_to_session(self, ui_module, monkeypatch):
        """无 window_id 时回退会话查找（旧调用方兼容）。"""
        win2 = SimpleNamespace(_window_id="w2", _current_session_id="s2", _is_destroyed=False)
        tm = SimpleNamespace(_windows=[SimpleNamespace(_window_id="w1", _current_session_id="s1", _is_destroyed=False), win2])
        monkeypatch.setattr(ui_module, "_resolve_tab_manager", lambda: tm)
        svc = Mock()
        ui_module._SwitchReceiver(svc).on_switch_requested("D:/wt", "s2", "session", "")
        svc.switch_to_worktree.assert_called_once_with(win2, "D:/wt", scope="session", session_id="s2")

    def test_unknown_locator_aborts(self, ui_module, monkeypatch):
        """两者都定位不到 → 放弃切换，不碰活跃窗口。"""
        tm = SimpleNamespace(_windows=[SimpleNamespace(_window_id="w1", _current_session_id="s1", _is_destroyed=False)])
        monkeypatch.setattr(ui_module, "_resolve_tab_manager", lambda: tm)
        svc = Mock()
        ui_module._SwitchReceiver(svc).on_switch_requested("D:/wt", "s-other", "project", "w-other")
        svc.switch_to_worktree.assert_not_called()

    def test_destroyed_window_skipped(self, ui_module, monkeypatch):
        """已销毁窗口不当目标（关窗后残留引用）。"""
        tm = SimpleNamespace(_windows=[SimpleNamespace(_window_id="w1", _current_session_id="s1", _is_destroyed=True)])
        monkeypatch.setattr(ui_module, "_resolve_tab_manager", lambda: tm)
        svc = Mock()
        ui_module._SwitchReceiver(svc).on_switch_requested("D:/wt", "s1", "project", "w1")
        svc.switch_to_worktree.assert_not_called()

    def test_empty_locator_aborts(self, ui_module, monkeypatch):
        tm = SimpleNamespace(_windows=[SimpleNamespace(_window_id="w1", _current_session_id="s1", _is_destroyed=False)])
        monkeypatch.setattr(ui_module, "_resolve_tab_manager", lambda: tm)
        svc = Mock()
        ui_module._SwitchReceiver(svc).on_switch_requested("D:/wt", "", "project", "")
        svc.switch_to_worktree.assert_not_called()

    def test_bridge_signal_requires_five_params(self):
        """行为断言：信号为 (path, session_id, scope, window_id, project) 五参，缺参必须失败。"""
        import importlib.util as _imp
        p = _UI / "change_bridge.py"
        spec = _imp.spec_from_file_location("_wt_bridge_t", p)
        mod = _imp.module_from_spec(spec)
        spec.loader.exec_module(mod)
        bridge = mod.WorktreeChangeBridge()
        for args in (("only-path",), ("path", "session"), ("path", "session", "project"), ("path", "session", "project", "w1")):
            with pytest.raises(TypeError):
                bridge.switchRequested.emit(*args)
        bridge.switchRequested.emit("path", "session", "project", "w1", "P")  # 不抛即通过

    def test_receiver_passes_project(self, ui_module, monkeypatch):
        """接收端把发起会话项目传给 switch_to_worktree（窗口当前项目可能不同）。"""
        win1 = SimpleNamespace(_window_id="w1", _current_session_id="s1", _is_destroyed=False)
        tm = SimpleNamespace(_windows=[win1])
        monkeypatch.setattr(ui_module, "_resolve_tab_manager", lambda: tm)
        svc = Mock()
        ui_module._SwitchReceiver(svc).on_switch_requested("D:/wt", "s-gone", "project", "w1", "项目B")
        svc.switch_to_worktree.assert_called_once_with(
            win1, "D:/wt", scope="project", session_id="s-gone", project="项目B"
        )

    def test_receiver_resolves_project_from_session(self, ui_module, monkeypatch):
        """project 缺省时按 session_id 解析发起会话项目（不依赖窗口当前项目）。"""
        win1 = SimpleNamespace(
            _window_id="w1",
            _current_session_id="s1",
            _is_destroyed=False,
            backend=SimpleNamespace(get_session_project=lambda sid: "项目B" if sid == "s-gone" else "项目A"),
        )
        tm = SimpleNamespace(_windows=[win1])
        monkeypatch.setattr(ui_module, "_resolve_tab_manager", lambda: tm)
        svc = Mock()
        ui_module._SwitchReceiver(svc).on_switch_requested("D:/wt", "s-gone", "project", "w1")
        svc.switch_to_worktree.assert_called_once_with(
            win1, "D:/wt", scope="project", session_id="s-gone", project="项目B"
        )

    def test_receiver_unknown_project_keeps_window_current(self, ui_module, monkeypatch):
        """解析不到项目时保持旧行为（不传 project，由 service 用窗口当前项目）。"""
        win1 = SimpleNamespace(_window_id="w1", _current_session_id="s1", _is_destroyed=False)
        tm = SimpleNamespace(_windows=[win1])
        monkeypatch.setattr(ui_module, "_resolve_tab_manager", lambda: tm)
        svc = Mock()
        ui_module._SwitchReceiver(svc).on_switch_requested("D:/wt", "s1", "project", "w1")
        svc.switch_to_worktree.assert_called_once_with(win1, "D:/wt", scope="project", session_id="s1")

class TestListCurrentWorktree:
    """回归：worktree 建在主仓库 .worktrees/ 下，list 的前缀判定会误标主仓库。"""

    def _stub_repo(self, monkeypatch, mod, main: str, wt: str):
        info = SimpleNamespace(
            worktrees=[
                SimpleNamespace(path=main, branch="main", is_main=True, ahead_main=0, behind_main=0),
                SimpleNamespace(path=wt, branch="feat-x", is_main=False, ahead_main=0, behind_main=0),
            ]
        )
        monkeypatch.setattr(mod.GitWorktreeDetector, "detect_git", staticmethod(lambda p: main))
        monkeypatch.setattr(mod.GitWorktreeDetector, "is_worktree", staticmethod(lambda p: False))
        monkeypatch.setattr(mod.GitWorktreeDetector, "get_repo_info", staticmethod(lambda root: info))
        monkeypatch.setattr(mod, "_merge_preview", lambda root, branch: "")

    def test_current_mark_uses_longest_match(self, tools, monkeypatch, tmp_path):
        mod, _fake = tools
        main = str(tmp_path / "repo")
        wt = os.path.join(main, ".worktrees", "x")
        os.makedirs(wt)
        self._stub_repo(monkeypatch, mod, main, wt)

        ctx = {"workdir": os.path.join(wt, "sub"), "session_id": "s-1"}
        os.makedirs(os.path.join(wt, "sub"))
        result = mod._worktree_manage_impl(ctx, action="list")
        assert result.success, getattr(result, "error", "")
        lines = result.content.splitlines()
        main_line = next(line for line in lines if line.startswith(f"- {main}"))
        wt_line = next(line for line in lines if line.startswith(f"- {wt}"))
        assert "当前会话" not in main_line, f"worktree 内 cwd 误标到主仓库: {main_line}"
        assert "当前会话" in wt_line, f"worktree 未标记当前会话: {wt_line}"

    def test_list_accepts_path_when_workdir_invalid(self, tools, monkeypatch, tmp_path):
        """会话 cwd 指向已删目录时，显式 path 必须能兜底列出工作树。"""
        mod, _fake = tools
        main = str(tmp_path / "repo")
        wt = os.path.join(main, ".worktrees", "x")
        os.makedirs(wt)
        self._stub_repo(monkeypatch, mod, main, wt)

        ctx = {"workdir": str(tmp_path / "deleted-dir"), "session_id": "s-1"}
        result = mod._worktree_manage_impl(ctx, action="list", path=main)
        assert result.success, getattr(result, "error", "")
        assert wt in result.content
