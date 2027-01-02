"""按宿主清单选择 UI 装载模式。只交给渲染端挂载数据和当前代的授权检查。"""

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Callable
from weakref import WeakValueDictionary

from ..dependencies import frontend_compat
from . import _manager

_LAYOUT = "service.desktop-studio:layout"
_compiled = WeakValueDictionary()


@dataclass(frozen=True, slots=True)
class Mount:
    kind: str
    entry: Path | None = None
    config: object = None
    layout: bool = False
    observe_process: Callable | None = None
    authorize: Callable | None = None


def mount_plan(name, root, *, loaded, atomic, isolated, native):
    from drifox_zero.capabilities import catalog
    from drifox_zero.loaders._source_file import read_manifest_bytes
    from drifox_zero.loaders.stdio_ui import ViewSpec, uses_stdio_ui

    manager = _manager()
    info = manager.get_plugin(name)
    if info is None or info.path != root:
        info = None
        path = root / ".drifox-plugin/plugin.json"
        manifest = json.loads(read_manifest_bytes(path)) if path.exists() else {}
    else:
        manifest = info.manifest
    if not frontend_compat.evaluate(manifest, "pyqt5")["load_ui"]:
        return Mount("skip")
    strict = os.environ.get("DRIFOX_REQUIRE_ISOLATED_UI") == "1"
    observe = getattr(getattr(info, "runtime", None), "observe_process", None)
    if uses_stdio_ui(manifest):
        spec = ViewSpec.parse(manifest)
        if spec.view == "appkit" and strict:
            raise PermissionError("严格隔离模式不允许进程内原生库")

        def authorize(*, live_only=False):
            if info is None:
                return
            if manager.get_plugin(name) is not info or info.load_blocked or info.disabled_by_user:
                raise PermissionError("插件已停用")
            if not live_only:
                if verify := getattr(info, "verify_ui_grant", None):
                    verify()
                if getattr(info, "_manifest_revision", None) and not info.manifest_matches_disk():
                    raise PermissionError("界面清单已改变")

        authorize(live_only=True)
        return Mount("stdio", config=spec, observe_process=observe, authorize=authorize)
    directory = frontend_compat.pyqt5_directory(root)
    entry = directory / "__init__.py"
    if not entry.is_file():
        if entry.exists() or directory != root / "ui":
            raise ValueError(f"界面入口尚不完整 {entry}")
        return Mount("removed")
    caps = manifest.get("capabilities") or ()
    if "ui.slots" in caps and loaded and catalog.get("ui.slots") is None:
        raise ValueError("需要重启加载新版 UI 能力目录")
    layout = manifest.get("ui_atomic_layout", False)
    if layout is not False or atomic:
        if layout is not True or set(caps) != {_LAYOUT} or {"ui_worker", "ui_process", "service_process"}.intersection(manifest):
            raise ValueError("事务布局要求 ui_atomic_layout=true、仅 layout 能力且无独立进程入口")
    if "ui_worker" in manifest and {"ui_process", "service_process"}.intersection(manifest):
        raise ValueError("ui_worker 与完整进程隔离入口互斥")
    if "ui_process" in manifest:
        return Mount("process", config=deepcopy(manifest["ui_process"]), observe_process=observe)
    if strict and not getattr(info, "is_system", False):
        raise PermissionError("严格模式拒绝在主进程加载第三方 UI")
    if isolated:
        raise PermissionError("不能在重载期间取消 UI 进程隔离")
    if "ui_worker" in manifest:
        if not (directory / "worker.py").is_file():
            raise ValueError("缺少 ui/worker.py")
        return Mount("worker", entry, deepcopy(manifest["ui_worker"]), _LAYOUT in caps, observe)
    if native or "service_process" in manifest:
        raise PermissionError("不能在重载期间取消业务进程隔离")
    return Mount("atomic" if layout else "python", entry, layout=_LAYOUT in caps)


def bind_ui_module(module, root, owner):
    from ..loaders.legacy_sdk import bind_imports

    module.__dict__["__drifox_service_origin__"] = (owner, "ui")
    bind_imports(module, root)


def _compile(name, path, source, compiler, prepared=None):
    raw = source.encode("utf-8") if isinstance(source, str) else source
    key = (name, str(path), sha256(raw).digest(), type(source))
    code = _compiled.get(key)
    if code is None:
        if isinstance(source, bytes):
            from ..loaders.tool_preflight import take_child_code

            prepared = take_child_code(path, source)
        code = prepared if prepared is not None else compiler(source, str(path))
        _compiled[key] = code
    return code


def compile_child(name, path, directory, compiler):
    from drifox_zero.loaders._source_file import read_source

    source = Path(path)
    if directory is not None:
        relative = source.absolute().relative_to(directory.absolute())
        if ".." in relative.parts or any((directory / part).is_symlink() for part in relative.parents):
            raise ImportError(f"UI 子模块目录不可信: {path}")
    return _compile(name, source, read_source(source), compiler)


def compile_entry(name, path, root, compiler, *, trial=False):
    """缓存和预编译不能绕过本次源码、权限和入口检查。"""
    from drifox_zero.contracts.manifest_schema import read_manifest_module_prefixes
    from drifox_zero.loaders._ast_guard import guard_plugin_module
    from drifox_zero.loaders._source_file import read_entry_text

    source = read_entry_text(path)
    prepared = None
    options = {}
    if not trial:
        from ..loaders.tool_preflight import take_code

        prepared = take_code(path, source)
        options["allowed_sys_modules"] = read_manifest_module_prefixes(root)
    if not guard_plugin_module(
        source, path, require_register=True, component="UITrial" if trial else "UIPluginRegistry",
        entry_names=("register_ui",), plugin_dir=root, **options,
    ):
        raise ValueError("ui/__init__.py 未通过宿主检查，请检查 register_ui 和模块写入")
    return _compile(name, path, source, compiler, prepared)
