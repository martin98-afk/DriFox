# -*- coding: utf-8 -*-
"""plugin-marketplace 前置插件递归安装（P2）。

覆盖：
- resolve_plugin_deps：拓扑序、已装跳过、缺失上报、optional 缺失放行、深度上限
- install_with_dependencies：前置先装、失败中止、已装走 update、禁用前置拦截

全部用假 installer（不联网、不落盘），只验证编排逻辑。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN_MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
UI_DIR = PLUGIN_MARKETPLACE / "ui"

# ⚠ 不能用 `sys.path.insert(PLUGIN_MARKETPLACE)` + `from ui.installer import ...`：
# 多个插件都有顶层 `ui` 包，pytest 收集期谁先 import 谁占住 sys.modules["ui"]，
# 本测试会随执行顺序（-k 过滤、随机序）时通时挂。改为按唯一包名加载。
_PKG = "_marketplace_ui_under_test"


def _load_installer():
    """按唯一包名加载 plugin-marketplace 的 ui 包，返回 installer 模块。"""
    mod_name = f"{_PKG}.installer"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    if _PKG not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            _PKG, UI_DIR / "__init__.py", submodule_search_locations=[str(UI_DIR)]
        )
        assert spec is not None and spec.loader is not None
        pkg = importlib.util.module_from_spec(spec)
        sys.modules[_PKG] = pkg
        spec.loader.exec_module(pkg)
    return importlib.import_module(mod_name)


def _meta(name: str, version: str = "1.0.0", deps=None) -> dict:
    meta = {"name": name, "version": version}
    if deps is not None:
        meta["dependencies"] = {"plugins": deps}
    return meta


class _FakeInstaller:
    """只实现编排依赖的方法，install/update 记录调用顺序。"""

    def __init__(self, installed=None, market=None, fail_on=None, disabled=None):
        self._installed = dict(installed or {})
        self._market = dict(market or {})
        self._fail_on = set(fail_on or ())
        self._disabled = set(disabled or ())
        self.calls: list[tuple[str, str]] = []
        self.last_error = ""

    # ── 被编排调用的接口 ──
    def get_installed_map(self, use_cache: bool = True):
        return dict(self._installed)

    def get_installed_version(self, name):
        return self._installed.get(name)

    def get_status_map(self):
        return {n: ("disabled" if n in self._disabled else "enabled") for n in self._installed}

    def install(self, meta):
        name = meta.get("name", "")
        self.calls.append(("install", name))
        if name in self._fail_on:
            self.last_error = "boom"
            return False
        self._installed[name] = meta.get("version")
        return True

    def update(self, meta):
        name = meta.get("name", "")
        self.calls.append(("update", name))
        if name in self._fail_on:
            self.last_error = "boom"
            return False
        self._installed[name] = meta.get("version")
        return True

    def find_meta(self, name):
        return self._market.get(name)


def _bind(monkeypatch):
    """把 PluginInstaller 的编排方法挂到假对象上（不构造真实实例）。"""
    PluginInstaller = _load_installer().PluginInstaller

    for attr in ("resolve_plugin_deps", "install_with_dependencies", "_default_find_meta"):
        fn = getattr(PluginInstaller, attr)
        setattr(_FakeInstaller, attr, fn)
    # _default_find_meta 在假对象上走 market 字典，避免读真实市场缓存
    _FakeInstaller._default_find_meta = lambda self, name: self.find_meta(name)
    return _FakeInstaller


# ── resolve_plugin_deps ──────────────────────────────


def test_resolve_orders_dependency_first(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(market={"base": _meta("base")})
    plan, missing = inst.resolve_plugin_deps(_meta("app", deps={"base": ">=1"}))
    assert missing == []
    assert [m["name"] for m in plan] == ["base"]


def test_resolve_transitive_chain(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(
        market={
            "mid": _meta("mid", deps={"base": ">=1"}),
            "base": _meta("base"),
        }
    )
    plan, missing = inst.resolve_plugin_deps(_meta("app", deps={"mid": ">=1"}))
    assert missing == []
    assert [m["name"] for m in plan] == ["base", "mid"]


def test_resolve_skips_satisfied_installed(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(installed={"base": "2.0.0"}, market={"base": _meta("base", "2.0.0")})
    plan, missing = inst.resolve_plugin_deps(_meta("app", deps={"base": ">=1"}))
    assert plan == []
    assert missing == []


def test_resolve_includes_installed_but_version_mismatch(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(installed={"base": "1.0.0"}, market={"base": _meta("base", "2.0.0")})
    plan, missing = inst.resolve_plugin_deps(_meta("app", deps={"base": ">=2"}))
    assert [m["name"] for m in plan] == ["base"]


def test_resolve_reports_missing(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(market={})
    plan, missing = inst.resolve_plugin_deps(_meta("app", deps={"ghost": ">=1"}))
    assert plan == []
    assert missing == ["ghost"]


def test_resolve_optional_missing_is_not_reported(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(market={})
    plan, missing = inst.resolve_plugin_deps(_meta("app", deps={"ghost": {"version": ">=1", "optional": True}}))
    assert plan == []
    assert missing == []


def test_resolve_cycle_does_not_hang(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(market={"a": _meta("a", deps={"b": ">=1"}), "b": _meta("b", deps={"a": ">=1"})})
    plan, missing = inst.resolve_plugin_deps(_meta("app", deps={"a": ">=1"}))
    assert missing == []
    assert sorted(m["name"] for m in plan) == ["a", "b"]


def test_resolve_respects_max_depth(monkeypatch):
    cls = _bind(monkeypatch)
    # 5 层链，max_depth=2 → 只解析到第 2 层
    market = {f"p{i}": _meta(f"p{i}", deps={f"p{i + 1}": ">=1"}) for i in range(5)}
    market["p5"] = _meta("p5")
    inst = cls(market=market)
    plan, _ = inst.resolve_plugin_deps(_meta("app", deps={"p0": ">=1"}), max_depth=2)
    assert len(plan) <= 3


def test_resolve_empty_name_returns_empty(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls()
    assert inst.resolve_plugin_deps({}) == ([], [])


# ── install_with_dependencies ────────────────────────


def test_install_installs_dependency_before_target(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(market={"base": _meta("base")})
    ok = inst.install_with_dependencies(_meta("app", deps={"base": ">=1"}))
    assert ok is True
    assert inst.calls == [("install", "base"), ("install", "app")]


def test_install_aborts_when_dependency_fails(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(market={"base": _meta("base")}, fail_on={"base"})
    ok = inst.install_with_dependencies(_meta("app", deps={"base": ">=1"}))
    assert ok is False
    assert inst.calls == [("install", "base")]  # 目标未安装
    assert "base" in inst.last_error


def test_install_aborts_when_dependency_missing_from_market(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(market={})
    ok = inst.install_with_dependencies(_meta("app", deps={"ghost": ">=1"}))
    assert ok is False
    assert inst.calls == []
    assert "ghost" in inst.last_error


def test_install_updates_installed_dependency_on_version_mismatch(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(installed={"base": "1.0.0"}, market={"base": _meta("base", "2.0.0")})
    ok = inst.install_with_dependencies(_meta("app", deps={"base": ">=2"}))
    assert ok is True
    assert inst.calls == [("update", "base"), ("install", "app")]


def test_install_blocks_when_dependency_left_disabled(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls(market={"base": _meta("base")}, disabled={"base"})
    ok = inst.install_with_dependencies(_meta("app", deps={"base": ">=1"}))
    assert ok is False
    assert "禁用" in inst.last_error
    assert inst.calls == [("install", "base")]  # 目标未安装


def test_install_without_deps_behaves_like_plain_install(monkeypatch):
    cls = _bind(monkeypatch)
    inst = cls()
    ok = inst.install_with_dependencies(_meta("solo"))
    assert ok is True
    assert inst.calls == [("install", "solo")]
