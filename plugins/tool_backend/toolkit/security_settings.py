"""安全设置的宿主操作。仅管理宿主自己的删除备份目录。"""

import shutil

from ..dependencies import base_paths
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
