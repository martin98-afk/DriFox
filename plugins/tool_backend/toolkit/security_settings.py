"""安全设置的宿主操作。仅管理宿主自己的删除备份目录。"""

import shutil

from ..dependencies import base_paths, file_operation_recorder
from .sandbox import APPROVAL_MODES, APPROVAL_TIMEOUT_ACTIONS, APPROVAL_TIMEOUT_MAX_SEC, read_approval_policy


def set_execution_mode(cfg, mode):
    if mode not in ("read-only", "write", "write+net", "off"):
        raise ValueError("未知的执行权限")
    if mode != "off":
        cfg.set("os_sandbox.level", mode)
    cfg.set("os_sandbox.enabled", mode != "off")
    cfg.save()


def set_approval(cfg, **changes):
    values = read_approval_policy(cfg)
    if changes.keys() - values.keys():
        raise ValueError("未知审批设置")
    values.update(changes)
    if values["mode"] not in APPROVAL_MODES or values["timeout_action"] not in APPROVAL_TIMEOUT_ACTIONS:
        raise ValueError("未知审批策略")
    if not isinstance(values["ai_model"], str) or not 0 <= int(values["timeout_sec"]) <= APPROVAL_TIMEOUT_MAX_SEC:
        raise ValueError("无效的审核模型或超时时间")
    values["timeout_sec"] = int(values["timeout_sec"])
    cfg.set("approval", values)
    cfg.save()


def snapshot_dir():
    return base_paths.get_app_data_dir() / "backups" / "deletes"


def snapshot_stats():
    root = snapshot_dir()
    count = size = 0
    for path in root.rglob("*"):
        try:
            if path.is_file() and not path.is_symlink():
                size += path.stat().st_size
                count += 1
        except OSError:
            continue
    return count, size


def clear_snapshots():
    root = snapshot_dir()
    if root.is_symlink() or root.parent.is_symlink():
        raise ValueError("删除备份目录不能是符号链接")
    if root.exists():
        shutil.rmtree(root)


# 仅向设置界面投影可编辑项。内部路径、执行器和配置对象不出服务。
_LISTS = {
    "path_whitelist": "path.whitelist",
    "path_blacklist": "path.blacklist",
    "allow_prefixes": "command.allow_prefixes",
    "confirm_prefixes": "command.confirm_prefixes",
    "blacklist_domains": "network.blacklist_domains",
    "delete_exempt": "delete.exempt_paths",
}
_LIMITS = {
    "job_memory_mb": "job_limits.memory_mb",
    "job_active_process": "job_limits.active_process",
    "job_cpu_time_ms": "job_limits.cpu_time_ms",
    "backup_limit_mb": "backup_limit_mb",
}
_SWITCHES = {
    "sandbox_enabled": "sandbox_enabled",
    "delete_protection": "delete_protection",
    "network_enabled": "network.enabled",
    "sys_tools_bypass": "sys_tools_bypass",
    "trash_enabled": "delete.trash_enabled",
}


_MAX = {"job_memory_mb": 65536, "job_active_process": 1024, "job_cpu_time_ms": 3600000, "backup_limit_mb": 102400}
_APPROVAL = {
    "approval_mode": "mode",
    "approval_model": "ai_model",
    "approval_timeout": "timeout_sec",
    "approval_action": "timeout_action",
}


def _config():
    from .sandbox import SandboxConfig

    return SandboxConfig.get_instance()


def cleanup_backups():
    """启动和手动清理均以执行时配置为准，调用方不能指定目录或配额。"""
    limit = _read_limit(_config(), "backup_limit_mb")
    if limit <= 0:
        return {"edits": 0, "snapshots": 0}
    removed = file_operation_recorder.cleanup_backups_partitioned(base_paths.get_app_data_dir() / "backups", limit)
    return {
        "edits": len(removed.get("file_backups_removed") or []),
        "snapshots": len(removed.get("snapshots_removed") or []),
    }


def _read_limit(cfg, path):
    try:
        return int(cfg.get(path) or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def security_view():
    """供原生、安全设置网页共同使用的独立状态，不返回凭据或任意配置。"""
    import sys
    from .sandbox import os_sandbox_requested, sandbox_backend

    cfg = _config()
    approval = read_approval_policy(cfg)
    values = {
        **{key: list(cfg.get(path) or []) for key, path in _LISTS.items()},
        **{key: _read_limit(cfg, path) for key, path in _LIMITS.items()},
        **{key: bool(cfg.get(path)) for key, path in _SWITCHES.items()},
        **{key: approval[name] for key, name in _APPROVAL.items()},
        "windows_file_access": str(cfg.get("windows_file_access") or "off"),
        "os_level": str(cfg.get("os_sandbox.level") or "off") if cfg.get("os_sandbox.enabled") else "off",
    }
    checks = cfg.get("sandbox_enabled") is True
    restricted = os_sandbox_requested(cfg)
    return {
        "values": values,
        "load_error": bool(cfg.load_error),
        "execution_disabled": cfg.get("os_sandbox.enabled") is False,
        "has_backend": bool(sandbox_backend()),
        "show_network_mode": sys.platform == "darwin" or cfg.get("os_sandbox.level") == "write+net",
        "checks": checks,
        "network_rules": checks and values["network_enabled"],
        "delete_exemptions": (checks and values["delete_protection"]) or (not restricted and values["trash_enabled"]),
        "trash_available": not restricted,
        "rule_count": sum(len(values[k]) for k in _LISTS if k != "delete_exempt"),
    }


def update_approval(**changes):
    set_approval(_config(), **changes)
    return security_view()


def change_rule(key, *, add=None, remove=None):
    """每次在所有者当前列表上操作，拒绝越界及未知规则。"""
    if key not in _LISTS or (add is None) == (remove is None):
        raise ValueError("无效的安全规则")
    entries = list(_config().get(_LISTS[key]) or [])
    if add is not None:
        if not isinstance(add, str) or not add.strip():
            raise ValueError("无效的规则内容")
        if add not in entries:
            entries.append(add)
    elif type(remove) is int and 0 <= remove < len(entries):
        entries.pop(remove)
    return change_security(key, entries)


def change_security(key, raw):
    """成功后返回重新读取的状态。拒绝任意点路径，非法输入不写配置。"""
    import json

    cfg = _config()
    if key == "os_level":
        set_execution_mode(cfg, raw)
        return security_view()
    if key in _APPROVAL:
        return update_approval(**{_APPROVAL[key]: raw})
    if key in _LISTS:
        path = _LISTS[key]
        entries = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(entries, list) or any(type(v) not in (str, int, float) for v in entries):
            raise ValueError("无效的安全规则列表")
        value = [str(v) for v in entries]
    elif key in _SWITCHES:
        path = _SWITCHES[key]
        if type(raw) is bool:
            value = raw
        elif isinstance(raw, str) and raw.lower() in ("true", "false"):
            value = raw.lower() == "true"
        else:
            raise ValueError("无效的安全开关")
    elif key in _LIMITS:
        path = _LIMITS[key]
        if type(raw) not in (str, int, float) or not 0 <= float(raw) <= _MAX[key]:
            raise ValueError("超出资源限制范围")
        value = int(float(raw))
    elif key == "windows_file_access" and raw in ("read-only", "write", "off"):
        path, value = key, raw
    else:
        raise ValueError("未知安全选项")
    if cfg.get(path) != value:
        cfg.set(path, value)
        cfg.save()
    return security_view()
