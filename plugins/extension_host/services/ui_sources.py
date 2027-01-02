"""界面插件来源和清单校验。查找启动动画时不启动宿主，不执行插件代码。"""

from functools import lru_cache
from pathlib import Path

from . import _manager


def preview_source_v1(project, expected):
    from . import studio

    return studio.preview_source_v1(project, expected)


def matches_work_v1(project, name, files):
    from . import studio

    return studio.matches_work_v1(project, name, files)


def check_snapshot_v1(project, name, version, files):
    from . import studio

    studio.check_snapshot_v1(project, name, version, files)


def trial_changed_v1(files, baseline, selected):
    from . import studio

    return studio.trial_changed_v1(files, baseline, selected)


def snapshot_v1(project, name, version, previous=""):
    from . import studio

    return studio.snapshot_v1(project, name, version, previous)


def review_trial(**request):
    from .studio import review_trial as review

    return review(**request)


def copy_installed(project, name):
    from . import studio

    return studio.copy_installed(project, name)


def check_installed(name, baseline):
    from . import studio

    studio.check_installed(name, baseline)


def accept_request_v1(project, plugin, request_id, invalid_first):
    from . import studio_requests

    return studio_requests.accept_request_v1(project, plugin, request_id, invalid_first)


_COMPONENT = "startup_animation"


def _eligible(plugin) -> bool:
    from drifox_zero.plugin_deps import declared_of

    # 动画先于运行时，不可依赖其他插件、第三方 deps 或宿主服务。
    return (
        plugin.plugin_type in ("system", "user")
        and plugin.has_component(_COMPONENT)
        and plugin.name == plugin.path.name
        and not plugin.load_blocked
        and not declared_of(plugin)
        and not (plugin.path / "deps").exists()
    )


def animation_options() -> list[dict[str, str]]:
    from ..contracts import plugin_display

    pm = _manager()
    options = [{"value": "off", "label": "关闭"}]
    for plugin in pm.get_enabled_plugins():
        if _eligible(plugin) and pm.is_component_enabled(plugin.name, _COMPONENT):
            options.append(
                {
                    "value": f"{plugin.plugin_type}/{plugin.name}",
                    "label": plugin_display.plugin_display_name(plugin.manifest) or plugin.name,
                }
            )
    return options


def _animation_file(pm, root: Path, kind: str, name: str) -> Path | None:
    directory = root / name
    entry = directory / _COMPONENT / "__init__.py"
    if not entry.is_file() or entry.resolve() != root.resolve() / name / _COMPONENT / "__init__.py":
        return None
    plugin = pm._scan_one_plugin_dir(directory, kind, activate=False)
    return entry.resolve() if plugin and _eligible(plugin) else None


def animation_entry(entry) -> Path | None:
    """播放进程重新验证真实路径和当前清单。父进程选定之后文件仍可能被换掉。"""
    from drifox_zero.plugin_deps import PLUGIN_NAME_RE
    from ..dependencies import base_paths, safe_mode

    path = Path(entry).resolve()
    if safe_mode.is_safe_mode() or len(path.parents) < 3 or path.parts[-2:] != (_COMPONENT, "__init__.py"):
        return None
    name = path.parents[1].name
    if not PLUGIN_NAME_RE.fullmatch(name):
        return None
    pm = _manager()
    if path.parents[2] == pm._SYSTEM_PLUGIN_DIR.resolve():
        return _animation_file(pm, pm._SYSTEM_PLUGIN_DIR, "system", name)
    root = base_paths.get_app_data_dir() / pm._USER_PLUGIN_DIR_NAME
    if path.parents[2] == root.resolve():
        return _animation_file(pm, root, "user", name)
    return None


def resolve_animation(selection, disabled, disabled_components, enabled) -> Path | None:
    from drifox_zero.plugin_deps import PLUGIN_NAME_RE
    from ..dependencies import base_paths, safe_mode

    kind, _, name = str(selection).partition("/")
    if safe_mode.is_safe_mode() or kind not in ("system", "user") or not PLUGIN_NAME_RE.fullmatch(name):
        return None
    if name in (disabled or []) or f"{name}:{_COMPONENT}" in (disabled_components or []):
        return None
    # 系统默认项首次运行还没有 enabled 记录。用户插件必须已启用且明确选中。
    if kind == "user" and name not in (enabled or []):
        return None
    pm = _manager()
    root = pm._SYSTEM_PLUGIN_DIR if kind == "system" else base_paths.get_app_data_dir() / pm._USER_PLUGIN_DIR_NAME
    return _animation_file(pm, root, kind, name)


def validate_trial(root):
    info = _manager()._scan_one_plugin_dir(root, "user", activate=False)
    if not info or info.load_blocked or info.manifest_warnings:
        reason = (info.manifest_warnings or info.api_reason or info.version_reason) if info else "清单无效"
        raise ValueError(f"宿主检查未通过 {reason}")
    if set(info.components) != {"ui"}:
        raise ValueError("灵感位只安装 UI 插件，不能连带启用其他组件")


def bundled_exists(name):
    return (_manager()._SYSTEM_PLUGIN_DIR / name).exists()


def studio_resource(relative):
    # 制作脚本只能来自随应用发布的系统技能。
    skills = _manager()._SYSTEM_PLUGIN_DIR / "system-skills/skills"
    path = skills / relative
    if not path.is_file() or not path.resolve().is_relative_to(skills.resolve()):
        raise ValueError(f"缺少内置制作资源 {path.name}，请修复或更新 DriFox 安装包")
    return path


@lru_cache(maxsize=2)
def _startup_themes(signature):
    """首屏先读资源，不初始化插件。路径和目录修改时间都参与缓存。"""
    paths = []
    for root, modified in signature:
        if modified is None:
            continue
        try:
            paths.extend(entry / "themes" for entry in sorted(root.iterdir()) if (entry / "themes").is_dir())
        except OSError:
            continue
    return tuple(paths)


def theme_paths() -> tuple[Path, ...]:
    from ..dependencies import base_paths, safe_mode

    pm = _manager()
    if pm.is_initialized():
        return tuple(pm.get_theme_paths())
    roots = [pm._SYSTEM_PLUGIN_DIR]
    if not safe_mode.is_safe_mode():
        roots.append(base_paths.get_app_data_dir() / pm._USER_PLUGIN_DIR_NAME)
    signature = []
    for root in roots:
        try:
            modified = root.stat().st_mtime_ns
        except OSError:
            modified = None
        signature.append((root, modified))
    default = roots[0] / "system-themes/themes"
    return tuple(dict.fromkeys((default, *_startup_themes(tuple(signature)))))
