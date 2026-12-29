"""界面插件来源和清单校验。查找启动动画时不启动宿主，不执行插件代码。"""

from pathlib import Path

from . import _manager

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


def resolve_animation(selection, disabled, disabled_components, enabled) -> Path | None:
    from drifox_zero.plugin_deps import PLUGIN_NAME_RE
    from ..dependencies import base_paths
    from ..dependencies import safe_mode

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
    directory = root / name
    entry = directory / _COMPONENT / "__init__.py"
    if not entry.is_file() or not entry.resolve().is_relative_to(root.resolve()):
        return None
    plugin = pm._scan_one_plugin_dir(directory, kind, activate=False)
    return entry.resolve() if plugin and _eligible(plugin) else None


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
