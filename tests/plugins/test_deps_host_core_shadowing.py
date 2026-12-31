# -*- coding: utf-8 -*-
"""回归测试：插件 deps 目录自带核心包副本导致同名双份模块互传类型

## 2026-12-07 线上事故

现象：大量插件更新热重载后，所有模型对话一律 `APIConnectionError("Connection error.")`，
只能重启应用恢复。

真实链条（已用真实依赖逐环节复现）：

1. `bili-scroll` 插件清单声明 `httpx>=0.27`（无上限）
2. 装机走 `uv pip install --target <plugin>/deps/`，解析出 **0.29.0**，而宿主自带 0.28.1
3. `ensure_deps_on_path` 把该 deps 目录插到 `sys.path[0]`
4. 进程里出现两份 httpx。一侧构造的 `httpx.Timeout` 交给另一侧的
   `Timeout()` / `Client()` 时，`isinstance(timeout, Timeout)` 失配 →
   整个 Timeout 对象被塞进 `read`/`connect` 槽
5. httpcore 执行 `self._sock.settimeout(timeout)` 抛
   `TypeError: 'httpx.Timeout' object cannot be interpreted as an integer or float`
6. openai 的 `_base_client` 把非 OpenAIError 全部包成
   `APIConnectionError("Connection error.")`，真实原因只留在 `__cause__`

修复分三层：
- A 安装器：`uv pip install --constraint` 把宿主已加载核心包钉到宿主版本
- B 加载器：含宿主核心包副本的 deps 目录降级到 `sys.path` 末尾（宿主优先命中）
- C 自检：建 client 时若 httpx/httpcore 来自不同安装位置，日志明确告警
"""

import sys
import types
from pathlib import Path

import pytest

from drifox_zero import deps_loader


# ─────────────────────── 跨副本类型失配的机制本身 ───────────────────────


def test_cross_copy_timeout_object_becomes_non_numeric():
    """机制验证：另一份 Timeout 被当成单值塞进 read 槽后才产生该 TypeError。

    这里不依赖真实 httpx 安装两份，用最小替身复刻「isinstance 失配 → 值原样
    落到 read」这一步，锁死故障语义，避免将来有人误以为 Timeout 只是个 dataclass。
    """
    import socket

    class ForeignTimeout:  # 模拟另一副本的 Timeout 类
        def __init__(self):
            self.read = 600.0
            self.connect = 60.0

    class LocalTimeout:  # 模拟本副本的 Timeout 类
        def __init__(self, timeout=None, *, connect=None, read=None, write=None, pool=None):
            # 与 httpx 同构：不是本类实例就当成「单值」铺到四个槽
            if isinstance(timeout, LocalTimeout):
                self.read = timeout.read
            else:
                self.read = timeout if read is None else read

    foreign = ForeignTimeout()
    wrapped = LocalTimeout(foreign)  # isinstance 失配 → 走单值分支

    assert wrapped.read is foreign, "失配后 read 槽里存的是 Timeout 对象本身，而不是 float"

    sock_a, sock_b = socket.socketpair()
    try:
        with pytest.raises(TypeError, match="cannot be interpreted as an integer or float"):
            sock_a.settimeout(wrapped.read)
    finally:
        sock_a.close()
        sock_b.close()


# ─────────────────────────── A: 安装侧约束 ───────────────────────────


def test_host_core_versions_reads_loaded_modules_only():
    """只统计已 import 进本进程的核心包：没加载说明宿主没真用它，不该钉。"""
    import httpx  # noqa: F401 - 确保已加载

    versions = deps_loader.host_core_versions()
    assert "httpx" in versions, "httpx 已 import，必须出现在版本表里"
    assert isinstance(versions["httpx"], str) and versions["httpx"]


def test_host_core_versions_skips_unloaded_packages(monkeypatch):
    """未加载的核心包不出现在结果里（否则会挡住插件对新版本的合理需求）。"""
    for name in list(deps_loader.HOST_CORE_PACKAGES):
        monkeypatch.delitem(sys.modules, name, raising=False)
    assert deps_loader.host_core_versions() == {}


def test_host_core_constraints_format():
    """constraint 必须是 pip 可解析的 `pkg==ver` 形式。"""
    import httpx  # noqa: F401

    constraints = deps_loader.host_core_constraints()
    assert constraints, "至少应有 httpx 的约束"
    for item in constraints:
        assert "==" in item
        name, _, ver = item.partition("==")
        assert name and ver and " " not in item


# ─────────────────────────── B: 注入顺序降级 ───────────────────────────


def _make_plugin_with_core_copy(root: Path, core_name: str) -> Path:
    """构造一个 deps/ 里带着核心包副本的插件目录。"""
    deps_dir = root / "deps"
    deps_dir.mkdir(parents=True)
    pkg = deps_dir / core_name
    pkg.mkdir()
    (pkg / "__init__.py").write_text("__version__ = '0.29.0'\n", encoding="utf-8")
    # 另一个普通依赖，用来证明降级不影响插件其它依赖可用
    (deps_dir / "some_other_pkg").mkdir()
    return root


def test_host_core_copies_detects_duplicate(tmp_path: Path, monkeypatch):
    """识别 deps 目录里的核心包副本（此处用已加载的 httpx 做样例）。"""
    import httpx  # noqa: F401 - 确保在 host_core_versions 里

    plugin = _make_plugin_with_core_copy(tmp_path / "plug", "httpx")
    hits = deps_loader._host_core_copies(plugin / "deps")
    assert "httpx" in hits


def test_ensure_deps_on_path_demotes_core_copy_dir(tmp_path: Path, monkeypatch):
    """含核心包副本的 deps 目录必须注入到 sys.path 末尾，让宿主那份先命中。

    这是「重启能恢复、热重载后全坏」的直接成因：谁先占住 sys.modules['httpx']
    谁就是进程内的 httpx，另一份的对象传过来必然类型失配。
    """
    import httpx  # noqa: F401 - 让 core 版本表里有 httpx

    plugin = _make_plugin_with_core_copy(tmp_path / "plug", "httpx")
    injected = deps_loader.ensure_deps_on_path(plugin)
    try:
        assert injected, "应注入至少一个路径"
        deps_str = str(plugin / "deps")
        assert deps_str in sys.path
        # 必须是最后一项：其后不再有任何可以抢先命中的路径
        assert sys.path[-1] == deps_str, (
            f"含核心包副本的 deps 必须降到 sys.path 末尾，实际位置 {sys.path.index(deps_str)}/{len(sys.path)}"
        )
    finally:
        deps_loader.remove_deps_from_path(plugin)


def test_ensure_deps_on_path_keeps_normal_plugin_at_front(tmp_path: Path):
    """不含核心包副本的插件不受影响：仍插到前面（保持既有优先级语义）。"""
    deps_dir = tmp_path / "deps"
    deps_dir.mkdir(parents=True)
    (deps_dir / "only_plugin_pkg").mkdir()

    injected = deps_loader.ensure_deps_on_path(tmp_path)
    try:
        assert injected
        deps_str = str(deps_dir)
        assert deps_str in sys.path
        idx = sys.path.index(deps_str)
        assert idx < 5, f"普通插件 deps 应保持在前部，实际位置 {idx}"
    finally:
        deps_loader.remove_deps_from_path(tmp_path)


# ─────────────────────── C: 建 client 时的版本自检 ───────────────────────


def test_http_stack_hygiene_silent_when_same_site(monkeypatch):
    """httpx 与 httpcore 同目录（正常安装）时不得产生任何告警。"""
    from loguru import logger

    import plugins.foundation.utils.http_client as hc

    records: list = []
    sink_id = logger.add(lambda m: records.append(m), level="WARNING")
    try:
        monkeypatch.setattr(hc, "_VERSION_HYGIENE_CHECKED", False)
        hc._check_http_stack_hygiene()
    finally:
        logger.remove(sink_id)

    assert records == [], f"同目录安装不应告警，实际 {[str(r) for r in records]}"


def test_http_stack_hygiene_warns_on_split_install(monkeypatch, tmp_path: Path):
    """httpx 与 httpcore 来自不同安装位置时必须告警，且信息里带两处路径。"""
    from loguru import logger

    import plugins.foundation.utils.http_client as hc

    fake_httpx = types.SimpleNamespace(
        __version__="0.29.0",
        __file__=str(tmp_path / "plugin_deps" / "httpx" / "__init__.py"),
    )
    monkeypatch.setattr(hc, "httpx", fake_httpx)
    monkeypatch.setattr(hc, "_VERSION_HYGIENE_CHECKED", False)

    records: list = []
    sink_id = logger.add(lambda m: records.append(m), level="WARNING")
    try:
        hc._check_http_stack_hygiene()
    finally:
        logger.remove(sink_id)

    assert records, "跨副本安装必须告警"
    text = " ".join(str(r) for r in records)
    assert "httpx" in text and "httpcore" in text
    assert "settimeout" in text or "类型失配" in text


def test_http_stack_hygiene_runs_only_once(monkeypatch, tmp_path: Path):
    """自检进程级只做一次：建 client 是热路径，不能每轮都算路径。"""
    from loguru import logger

    import plugins.foundation.utils.http_client as hc

    fake_httpx = types.SimpleNamespace(
        __version__="0.29.0",
        __file__=str(tmp_path / "a" / "httpx" / "__init__.py"),
    )
    monkeypatch.setattr(hc, "httpx", fake_httpx)
    monkeypatch.setattr(hc, "_VERSION_HYGIENE_CHECKED", False)

    records: list = []
    sink_id = logger.add(lambda m: records.append(m), level="WARNING")
    try:
        hc._check_http_stack_hygiene()
        first = len(records)
        hc._check_http_stack_hygiene()
        second = len(records)
    finally:
        logger.remove(sink_id)

    assert first >= 1
    assert second == first, "第二次调用不应重复告警"


def test_preload_host_core_before_injection(monkeypatch):
    """注入前必须先占位宿主核心包，否则插件代码可能抢先 import 同名包。

    sys.modules 是先到先得：被插件那份占住后，宿主后续 import 全走插件版本。
    """
    import httpx  # noqa: F401 - 真实已加载，用于断言不被删除

    for name in deps_loader.HOST_CORE_PACKAGES:
        monkeypatch.delitem(sys.modules, name, raising=False)

    assert "httpx" not in sys.modules
    deps_loader._preload_host_core_before_injection()
    assert "httpx" in sys.modules, "注入前必须把宿主 httpx 占进 sys.modules"
    assert sys.modules["httpx"].__version__ == httpx.__version__


def test_market_update_preserves_typeddict_identity_for_late_sdk_import(tmp_path):
    """用新解释器模拟插件先于模型加载，市场更新后首次请求才导入 SDK。"""
    import subprocess
    import textwrap

    script = textwrap.dedent("""
        import importlib
        import importlib.util
        import shutil
        import sys
        from pathlib import Path

        from drifox_zero import configure

        configure(Path.cwd())
        from drifox_zero import deps_loader

        root = Path(sys.argv[1])
        plugin = root / "plugins" / "sample"
        deps = plugin / "deps" / sys.platform
        deps.mkdir(parents=True)
        shutil.copyfile(importlib.util.find_spec("typing_extensions").origin, deps / "typing_extensions.py")
        deps_loader.ensure_deps_on_path(plugin)

        from pydantic import BaseModel
        import typing_extensions as before

        class First(BaseModel):
            value: str

        installer = importlib.import_module("plugins.plugin-marketplace.ui.installer")
        installer._drifox_dir = lambda: root
        installer.PluginInstaller._purge_plugin_module_cache("sample")

        import typing_extensions as after
        from openai import OpenAI

        assert before is after
        assert not Path(after.__file__).is_relative_to(deps)
    """)
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
