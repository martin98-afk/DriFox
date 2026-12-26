import pytest

from app.plugins.sdk import _SYMBOLS
from build import hidden_imports


def test_pyinstaller_includes_sdk_lazy_host_modules(monkeypatch):
    hooks = pytest.importorskip("PyInstaller.utils.hooks")

    monkeypatch.setattr(hooks, "collect_submodules", lambda _: [])
    modules = {module for module, _ in _SYMBOLS.values() if module.startswith("app.")}
    assert modules <= set(hidden_imports())
