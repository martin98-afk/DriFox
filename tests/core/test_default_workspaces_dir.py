# -*- coding: utf-8 -*-
"""默认项目目录根解析守卫（plugins.foundation.utils.app_paths.get_default_workspaces_dir）

口径：
- DRIFOX_DATA_DIR（测试/多实例隔离）优先，用户覆盖不得越权；
- 覆盖目录存在 → 用它；不存在/空 → 回退内置默认 ~/.drifox/workspaces；
- 解析函数只读不建目录（建目录由调用方 _ensure_temp_workdir 负责）。
"""
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from plugins.foundation.utils.app_paths import get_default_workspaces_dir


def test_env_isolated_instance_wins(tmp_path, monkeypatch):
    inst = tmp_path / "inst"
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(inst))
    assert get_default_workspaces_dir(str(tmp_path / "custom")) == inst.resolve() / "workspaces"


def test_override_existing_dir_used(tmp_path, monkeypatch):
    monkeypatch.delenv("DRIFOX_DATA_DIR", raising=False)
    custom = tmp_path / "projects"
    custom.mkdir()
    assert get_default_workspaces_dir(str(custom)) == custom.absolute()


def test_override_missing_falls_back(tmp_path, monkeypatch):
    monkeypatch.delenv("DRIFOX_DATA_DIR", raising=False)
    assert get_default_workspaces_dir(str(tmp_path / "nope")) == Path.home() / ".drifox" / "workspaces"


def test_empty_override_uses_builtin(monkeypatch):
    monkeypatch.delenv("DRIFOX_DATA_DIR", raising=False)
    assert get_default_workspaces_dir("") == Path.home() / ".drifox" / "workspaces"
    assert get_default_workspaces_dir() == Path.home() / ".drifox" / "workspaces"


def test_resolver_does_not_create_dirs(tmp_path, monkeypatch):
    monkeypatch.delenv("DRIFOX_DATA_DIR", raising=False)
    missing = tmp_path / "not-yet"
    get_default_workspaces_dir(str(missing))
    assert not missing.exists(), "解析函数不得在配置路径上建目录（可能来自他机同步）"


def test_validator_accepts_empty_and_existing_only(tmp_path):
    from plugins.foundation.utils.config import OptionalFolderPathValidator

    v = OptionalFolderPathValidator()
    assert v.validate("")
    assert v.validate(str(tmp_path))
    assert not v.validate(str(tmp_path / "nope"))
    assert v.correct("  ") == ""
