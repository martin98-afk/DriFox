"""制作中的 UI 只在本地容器实例化，不在正式注册表登记组件或命令。

这里隔离的是插件发现、模块名和 SDK 能力。与其它原生控件相同，Python 在主进程执行。
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
import importlib.util
import inspect
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

from PyQt5.QtWidgets import QWidget

from app.plugins.capabilities import catalog
from app.plugins.loaders._ast_guard import guard_plugin_module
from app.plugins.loaders.webview_imports import bind_ui_webview_imports, compile_ui_entry
from app.plugins.managers.plugin_manager import PluginManager
from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from app.utils.app_paths import get_app_data_dir
from app.utils.safe_mode import is_safe_mode


def _check_name(name: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name) or name.startswith("system-"):
        raise ValueError(f"不支持的插件目录名 {name!r}")


def _tree(root: Path) -> dict[Path, bytes]:
    """比对实际内容而非 mtime。拒绝链接和特殊文件，避免把试制目录之外的内容带入安装包。"""
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        raise ValueError(f"无效的插件目录 {root}")
    result = {}
    total = 0
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"不能试用含链接的插件 {rel}")
        if path.is_dir() or "__pycache__" in rel.parts or path.suffix == ".pyc":
            continue
        if not path.is_file() or ".git" in rel.parts:
            raise ValueError(f"请移除版本库或特殊文件 {rel}")
        total += path.stat().st_size
        if total > 32 * 1024 * 1024:
            raise ValueError("试用包超过 32 MiB，请先移除构建产物和非必要资源")
        result[rel] = path.read_bytes()
    return result


def _fingerprint(files: dict[Path, bytes]) -> dict[Path, bytes]:
    """非活跃项目只保留原插件的内容摘要，避免长时间持有整份文件和真实配置。"""
    return {path: sha256(data).digest() for path, data in files.items()}


def _materialize(files: dict[Path, bytes], dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=False)
    for rel, data in files.items():
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


class _Entries:
    """按正式签名绑定参数，仅收集本次试用的页面工厂。"""

    _keys = {
        "register_floating_card": "card_id",
        "register_window": "window_id",
        "register_workbench_tab": "page_id",
        "register_workspace_page": "page_id",
    }

    def __init__(self, name: str):
        self.name = name
        self.pages: dict[str, type] = {}
        self.details: dict[str, tuple[str, str]] = {}

    def __getattr__(self, method: str):
        if not method.startswith("register_") or not hasattr(UIPluginRegistry, method):
            raise AttributeError(method)

        def collect(*args, **kwargs):
            bound = inspect.signature(getattr(UIPluginRegistry, method)).bind(self, *args, **kwargs).arguments
            if bound.get("plugin_name") != self.name:
                raise ValueError("register_ui 中的 plugin_name 与清单不一致")
            if method in self._keys:
                key = bound[self._keys[method]]
                if not isinstance(key, str) or not key or key in self.pages:
                    raise ValueError(f"无效或重复的试用入口 {key}")
                live = UIPluginRegistry.get_instance()
                if method == "register_floating_card":
                    if bound["container"] not in ("top", "bottom", "left", "right", "full", "completion"):
                        raise ValueError(f"入口 {key} 的显示位置无效")
                    if bound["container"] == "completion" and key in {"command", "file_mention"}:
                        raise ValueError(f"入口 {key} 为系统保留名称")
                    current = live.get_floating_cards().get(key)
                elif method == "register_window":
                    current = live.get_window_info(key)
                else:
                    pages = (
                        live.get_workbench_tabs() if method == "register_workbench_tab" else live.get_workspace_pages()
                    )
                    current = next((p for p in pages if p.page_id == key), None)
                if current is not None and current.plugin_name != self.name:
                    raise ValueError(f"入口 {key} 已由 {current.plugin_name} 使用，请另取标识")
                self.pages[key] = bound["widget_class"]
                self.details[key] = (
                    str(bound.get("title") or self.name),
                    str(bound.get("container") or method.removeprefix("register_")),
                )

        return collect


_CHOICE = Path("ui/studio-choice.json")


@dataclass
class StudioChoice:
    question: str
    options: list[str]
    selected: str

    @classmethod
    def parse(cls, raw: bytes) -> StudioChoice:
        if len(raw) > 4096:
            raise ValueError("ui/studio-choice.json 超过 4 KB")
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"ui/studio-choice.json 格式有误，{exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("ui/studio-choice.json 需要一个对象")
        question, options, selected = data.get("question"), data.get("options"), data.get("selected")
        if not isinstance(question, str) or not question.strip() or len(question) > 45 or not question.isprintable():
            raise ValueError("ui/studio-choice.json 的 question 需要 1 到 45 个可见字符")
        if (
            not isinstance(options, list)
            or not 2 <= len(options) <= 3
            or not all(isinstance(s, str) and 0 < len(s) <= 6 and s.isprintable() and s.strip() == s for s in options)
            or len(set(options)) != len(options)
            or not isinstance(selected, str)
            or selected not in options
        ):
            raise ValueError("ui/studio-choice.json 需要 2 到 3 个不同的短选项，每项最多 6 字，selected 须在其中")
        return cls(question, options, selected)


@dataclass
class Revision:
    root: Path
    files: dict[Path, bytes]
    entry: str
    capabilities: list[str]
    title: str = ""
    placement: str = ""
    choice: StudioChoice | None = None

    def describe_access(self) -> str:
        labels = []
        for key in self.capabilities:
            spec = catalog.get(key)
            if key == "storage.data_dir":
                labels.append("获取本地数据目录")
            elif spec:
                labels.append(spec.summary)
            else:
                labels.append("全部能力" if key == "*" else key)
        return "、".join(labels) or "未申请宿主能力"


class UITrial:
    """每个制作任务各有一份工作区、试用快照与可回滚的安装记录。"""

    def __init__(self, plugin: str = ""):
        self.base = get_app_data_dir().resolve()
        self.folder = self.base / "plugin-studio" / uuid4().hex
        self.work = self.folder / "work"
        self.plugin = plugin
        self.baseline: dict[Path, bytes] | None = None
        self.revisions: list[Path] = []
        self.ready: Revision | None = None
        self._pending: Revision | None = None
        self._chosen: dict[str, str] = {}
        self.installed = False
        self.liked = 0
        self._module = ""
        if self.folder.parent.is_symlink() or self.folder.parent.is_junction():
            raise ValueError("试制根目录不能是链接")
        self.folder.mkdir(mode=0o700, parents=True)
        self.work.mkdir(mode=0o700)
        if plugin:
            _check_name(plugin)
            live = self._target(plugin)
            info = PluginManager.get_instance().get_plugin(plugin)
            if not info or info.plugin_type != "user" or info.overridden_by == "system" or info.path.resolve() != live:
                raise ValueError("只能复制当前启用的用户插件")
            originals = _tree(live)
            self.baseline = _fingerprint(originals)
            # 真实配置只在确认更新时原样带回，不复制进试制区。
            _materialize({k: v for k, v in originals.items() if k != Path("config.json")}, self.work / plugin)

    def _target(self, name: str) -> Path:
        root = self.base / "plugins"
        if root.is_symlink() or root.is_junction():
            raise ValueError("用户插件根目录不能是链接")
        return root / name

    def _snapshot(self, entry: str) -> Revision:
        if self.work.is_symlink() or self.work.resolve() != self.work:
            raise ValueError("试制目录不能是链接")
        roots = [p for p in self.work.iterdir() if p.is_dir() and not p.name.startswith(".")]
        if len(roots) != 1:
            raise ValueError(f"请在 {self.work} 下准备一个插件目录，当前找到 {len(roots)} 个")
        source = roots[0]
        _check_name(source.name)
        if self.plugin and self.plugin != source.name:
            raise ValueError("试制目录与目标插件名不符")
        files = _tree(source)
        if Path("config.json") in files:
            raise ValueError("config.json 是运行时配置，请使用清单的 config_schema")
        manifest = json.loads(files.get(Path(".drifox-plugin/plugin.json"), b"{}"))
        if manifest.get("name") != source.name or manifest.get("api_version") != 2:
            raise ValueError(".drifox-plugin/plugin.json 的 name 应与目录同名，api_version 应为 2")
        if not manifest.get("components", {}).get("ui") or Path("ui/__init__.py") not in files:
            raise ValueError("缺少 components.ui 或 ui/__init__.py")
        capabilities = manifest.get("capabilities")
        if not isinstance(capabilities, list) or catalog.unknown_declared(capabilities):
            raise ValueError("请在清单中显式声明所需的有效 capabilities，无需权限时使用 []")
        root = self.folder / "versions" / uuid4().hex / source.name
        if root.parent.parent.resolve() != root.parent.parent:
            raise ValueError("版本目录不能是链接")
        _materialize(files, root)
        info = PluginManager.get_instance()._scan_one_plugin_dir(root, "user", activate=False)
        if not info or info.load_blocked or info.manifest_warnings:
            reason = (info.manifest_warnings or info.api_reason or info.version_reason) if info else "清单无效"
            raise ValueError(f"宿主检查未通过 {reason}")
        if set(info.components) != {"ui"}:
            raise ValueError("灵感位只安装 UI 插件，不能连带启用其他组件")
        self.plugin = source.name
        choice = StudioChoice.parse(files[_CHOICE]) if _CHOICE in files else None
        return Revision(root, files, entry, capabilities, choice=choice)

    def load(self, parent: QWidget, entry: str = "") -> QWidget:
        self.close()
        revision = self._snapshot(entry)
        path = revision.root / "ui/__init__.py"
        if _tree(revision.root) != revision.files:
            raise ValueError("试用快照被改动，请重新加载工作区")
        source = path.read_text(encoding="utf-8")
        compile(source, str(path), "exec")
        if not guard_plugin_module(
            source, path, component="UITrial", entry_names=("register_ui",), plugin_dir=revision.root
        ):
            raise ValueError("ui/__init__.py 未通过宿主检查，请检查 register_ui 和模块写入")
        name = "ui_plugin_trial_" + uuid4().hex
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None:
            raise ImportError(str(path))
        self._module = name
        try:
            code = compile_ui_entry(spec, source, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            bind_ui_webview_imports(module, path.parent)
            module.__drifox_webview_imports__.trial = True
            exec(code, module.__dict__)
            registry = _Entries(self.plugin)
            module.register_ui(registry)
            if not revision.entry and len(registry.pages) == 1:
                revision.entry = next(iter(registry.pages))
            if revision.entry not in registry.pages:
                raise ValueError(f"请指定可试用的卡片、窗口或页面入口，可选 {list(registry.pages)}")
            revision.title, revision.placement = registry.details[revision.entry]
            widget = registry.pages[revision.entry](parent=parent)
            if not isinstance(widget, QWidget):
                raise TypeError("试用页面必须是 QWidget")
            choice = revision.choice
            if choice:
                if not callable(getattr(widget, "apply_studio_choice", None)):
                    raise ValueError("ui/studio-choice.json 需要页面实现 apply_studio_choice(value)")
                previous = self._chosen.get(choice.question)
                if previous and previous in choice.options and previous != choice.selected:
                    widget.apply_studio_choice(previous)
                    choice.selected = previous
            provider = getattr(widget, "set_context_provider", None)
            if callable(provider):
                provider(lambda: {"colors": {}, "preview": True})
            if callable(getattr(widget, "show_card", None)):
                widget.show_card()
            self._pending = revision
            if not (hasattr(widget, "_ready") and hasattr(widget, "view")):
                self.mark_ready()
            return widget
        except Exception, SystemExit:
            self.close()
            raise

    def choose(self, widget: QWidget, value: str) -> None:
        """只在活跃实例切换效果。用户确认安装前不改工作区和快照。"""
        choice = self.ready.choice if self.ready else None
        if not choice or self.installed or value not in choice.options:
            raise ValueError("当前版本没有此选项")
        if value != choice.selected:
            widget.apply_studio_choice(value)
            choice.selected = value
        self._chosen[choice.question] = value

    def mark_ready(self) -> None:
        """Web 页面握手并展示内容后才计入版本，失败的尝试不能安装。"""
        if self._pending is not None:
            self.ready, self._pending = self._pending, None
            self.revisions.append(self.ready.root)
            self.installed = False

    def close(self) -> None:
        self._pending = None
        self.ready = None
        name, self._module = self._module, ""
        if not name:
            return
        module = sys.modules.get(name)
        cleanup = getattr(module, "unload_ui", None)
        if callable(cleanup):
            with suppress(Exception):
                cleanup()
        for key in list(sys.modules):
            if key == name or key.startswith(name + "."):
                sys.modules.pop(key, None)

    def install(self) -> None:
        """只安装用户正在试用的快照。安装时重新检查两边有无外部改动。"""
        from app.core.services.plugin_host_service import (
            PluginHostService,
            resume_plugin_watcher,
            suppress_plugin_watcher,
        )

        from app.plugins.builtin_reloaders import register_builtin_reloaders
        from app.plugins.kernel import get_reloader_registry

        revision = self.ready
        if is_safe_mode() or revision is None:
            raise ValueError("请在正常模式下先成功试用插件")
        name = self.plugin
        _check_name(name)
        if self.folder.resolve() != self.folder or revision.root.resolve() != revision.root:
            raise ValueError("试制目录已改变")
        if _tree(revision.root) != revision.files or _tree(self.work / name) != revision.files:
            raise ValueError("源码已改变，重新加载并试用后才能安装")
        target = self._target(name)
        pm = PluginManager.get_instance()
        info = pm.get_plugin(name)
        update = self.baseline is not None
        originals = {}
        if update:
            if (
                not info
                or info.plugin_type != "user"
                or info.overridden_by == "system"
                or info.path.resolve() != target
                or _fingerprint(originals := _tree(target)) != self.baseline
            ):
                raise ValueError("原插件已改变，请保留当前修改并重新核对")
        elif info or target.exists() or target.is_symlink() or (pm._SYSTEM_PLUGIN_DIR / name).exists():
            raise ValueError("已有同名插件，请另取名称")
        if pm.is_safe_mode() or not pm.is_initialized():
            raise RuntimeError("插件管理器尚未就绪")
        target.parent.mkdir(parents=True, exist_ok=True)
        backup = self.folder / ("backup-" + uuid4().hex)
        pending = self.folder / ("install-" + uuid4().hex)
        install_files = dict(revision.files)
        if choice := revision.choice:
            settings = json.loads(install_files[_CHOICE])
            if settings["selected"] != choice.selected:
                settings["selected"] = choice.selected
                install_files[_CHOICE] = (json.dumps(settings, ensure_ascii=False, indent=2) + "\n").encode()
        config = Path("config.json")
        if config in originals:
            install_files[config] = originals[config]
        _materialize(install_files, pending)
        reload_plugin = PluginHostService.get_instance().reload_plugin_targeted
        register_builtin_reloaders(get_reloader_registry())
        suppress_plugin_watcher()
        moved = False
        try:
            if update:
                target.rename(backup)
            pending.rename(target)
            moved = True
            result = reload_plugin(name, action="updated" if update else "installed")
            if not result.get("ui") or not UIPluginRegistry.get_instance().is_loaded(name):
                raise RuntimeError("正式 UI 注册失败，已撤销此次安装")
        except Exception, SystemExit:
            if moved:
                target.rename(pending)
            if backup.exists():
                backup.rename(target)
            if moved:
                reload_plugin(name, action="updated" if update else "uninstalled")
            raise
        finally:
            resume_plugin_watcher()
        self.baseline = _fingerprint(install_files)
        self.installed = True
