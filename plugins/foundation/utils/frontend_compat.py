"""DriFox presentation/market compatibility; not a Zero manifest constraint."""

import re
from pathlib import Path

_TARGET = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_RESOURCE = ("themes", "startup_animation")
_BACKEND = (
    "agents", "services", "mcp", "skills", "tools", "model_adapters",
    "commands", "hooks", "providers", "transports", "context_tiers",
    "budget_resolvers", "storages", "hook_policies", "team_templates",
    "serializers", "loop_policies", "agent_runtimes", "stream_sinks",
)


def evaluate(manifest: dict, frontend: str) -> dict:
    """Check one active presentation. Legacy UI defaults to Qt; headless stays portable.

    Explicit declarations opt in to compatibility checking. Only an affirmative
    backend component declaration lets an incompatible presentation install in
    backend-only mode. A compatible declaration does not create a renderer.
    """
    components = manifest.get("components")
    components = components if isinstance(components, dict) else {}
    ui = components.get("ui") is True or bool(
        manifest.get("ui_process") or manifest.get("ui_worker")
    )
    backend = any(components.get(k) is True for k in _BACKEND)
    declared = "frontends" in manifest
    # Resource-only plugins still use existing theme/animation discovery, not
    # presentation adapters. Do not claim frontends support for them.
    if declared and not ui and any(components.get(k) is True for k in _RESOURCE):
        return dict(frontends=[], frontend=frontend, frontend_ok=False,
                    frontend_partial=False, frontend_reason="frontends 仅适用于 ui 呈现组件", load_ui=False)
    targets = manifest.get("frontends") if declared else (["pyqt5"] if ui else [])
    valid = not declared or (
        isinstance(targets, list) and 0 < len(targets) <= 16
        and all(isinstance(t, str) and _TARGET.fullmatch(t) for t in targets)
    )
    if not valid:
        return dict(frontends=[], frontend=frontend, frontend_ok=False,
                    frontend_partial=False, frontend_reason="无效的前端支持声明", load_ui=False)
    targets = list(dict.fromkeys(targets))
    match = frontend in targets or not targets
    partial = not match and backend
    reason = (
        f"当前前端 {frontend} 不支持该插件界面，后端能力仍可安装" if partial else
        f"当前前端 {frontend} 不支持该插件界面（需要 {' / '.join(targets)}）" if not match else ""
    )
    return dict(frontends=targets, frontend=frontend, frontend_ok=match or partial,
                frontend_partial=partial, frontend_reason=reason,
                load_ui=match and (bool(targets) or frontend == "pyqt5"))


def pyqt5_directory(plugin_root):
    """Prefer ui/pyqt5; only an absent directory permits legacy ui/ fallback."""
    legacy = Path(plugin_root) / "ui"
    current = legacy / "pyqt5"
    if current.is_symlink() or current.is_junction():
        raise PermissionError("PyQt5 呈现目录不允许链接")
    if current.exists():
        if not current.is_dir() or legacy.is_symlink() or legacy.is_junction():
            raise ValueError("PyQt5 呈现路径不是有效目录")
        return current
    return legacy
