# -*- coding: utf-8 -*-
"""PluginHost 变更路径归一化回归测试

背景：开发环境 get_app_data_dir() 返回相对路径 Path(".drifox")，PluginInfo.path
因此是 .drifox/plugins/<name>；而 watcher 侧 watch_paths 用 resolve() 注册，
watchfiles 吐出的 change_path 是绝对路径。_normalize_watch_path 原先只做斜杠
替换与大小写归一，两侧前缀永不相等：

- _identify_plugin_from_changes 返回 None（判为不属于任何已知插件）
- fallback _try_identify_new_plugins 靠父目录链读到 manifest 拿到插件名，
  但再比 plugin.path 仍不成立 → 打「丢弃误判」日志并跳过

表现为用户插件（如 .drifox/plugins/chat-companion）改文件不触发热重载，
系统插件因 _SYSTEM_PLUGIN_DIR 本就是绝对路径而不受影响。
"""

from app.core.services.plugin_host_service import PluginHostService


def _make_host() -> PluginHostService:
    """绕过 __init__（QObject/信号初始化）取裸实例——被测方法不依赖实例状态"""
    return PluginHostService.__new__(PluginHostService)


class TestNormalizeWatchPath:
    def test_relative_path_becomes_absolute(self, tmp_path, monkeypatch):
        """相对路径与等价绝对路径归一化后必须相等（核心回归）"""
        monkeypatch.chdir(tmp_path)
        rel = ".drifox/plugins/chat-companion"
        abs_path = tmp_path / ".drifox" / "plugins" / "chat-companion"
        assert PluginHostService._normalize_watch_path(rel) == PluginHostService._normalize_watch_path(abs_path)

    def test_backslash_and_case_insensitive(self, tmp_path, monkeypatch):
        """Windows 反斜杠与大小写差异仍归一到同一形态"""
        monkeypatch.chdir(tmp_path)
        a = str(tmp_path / ".drifox" / "plugins" / "chat-companion" / "ui" / "gallery.py")
        b = a.replace("/", "\\").upper()
        assert PluginHostService._normalize_watch_path(a) == PluginHostService._normalize_watch_path(b)

    def test_trailing_separator_stripped(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        base = str(tmp_path / ".drifox" / "plugins" / "chat-companion")
        assert PluginHostService._normalize_watch_path(base + "/") == PluginHostService._normalize_watch_path(base)


class TestIdentifyPluginWithRelativePluginPath:
    def test_absolute_change_matches_relative_plugin_path(self, tmp_path, monkeypatch):
        """绝对 change_path 必须能命中相对 plugin.path 的插件（修复前返回 None）"""
        monkeypatch.chdir(tmp_path)
        host = _make_host()
        change = str(tmp_path / ".drifox" / "plugins" / "chat-companion" / "ui" / "gallery.py")
        # _build_plugin_path_index 产出的 key 已是归一化形态
        prefixes = {
            PluginHostService._normalize_watch_path(".drifox/plugins/chat-companion"): "chat-companion",
        }
        assert host._identify_plugin_from_changes([(1, change)], prefixes) == "chat-companion"

    def test_plugin_root_itself_matches(self, tmp_path, monkeypatch):
        """插件根目录本身被标记变更时同样命中"""
        monkeypatch.chdir(tmp_path)
        host = _make_host()
        change = str(tmp_path / ".drifox" / "plugins" / "chat-companion")
        prefixes = {
            PluginHostService._normalize_watch_path(".drifox/plugins/chat-companion"): "chat-companion",
        }
        assert host._identify_plugin_from_changes([(1, change)], prefixes) == "chat-companion"

    def test_unrelated_path_still_unmatched(self, tmp_path, monkeypatch):
        """归一化不得让无关路径误命中"""
        monkeypatch.chdir(tmp_path)
        host = _make_host()
        change = str(tmp_path / ".drifox" / "backups" / "chat-companion" / "x.zip")
        prefixes = {
            PluginHostService._normalize_watch_path(".drifox/plugins/chat-companion"): "chat-companion",
        }
        assert host._identify_plugin_from_changes([(1, change)], prefixes) is None

    def test_cross_plugin_change_returns_all(self, tmp_path, monkeypatch):
        """跨插件批量变更仍返回 __ALL__"""
        monkeypatch.chdir(tmp_path)
        host = _make_host()
        changes = [
            (1, str(tmp_path / ".drifox" / "plugins" / "a" / "tools" / "t.py")),
            (1, str(tmp_path / ".drifox" / "plugins" / "b" / "ui" / "__init__.py")),
        ]
        prefixes = {
            PluginHostService._normalize_watch_path(".drifox/plugins/a"): "a",
            PluginHostService._normalize_watch_path(".drifox/plugins/b"): "b",
        }
        assert host._identify_plugin_from_changes(changes, prefixes) == "__ALL__"
