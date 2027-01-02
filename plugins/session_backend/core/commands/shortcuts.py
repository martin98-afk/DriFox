"""Fixed-location UI command bindings. Never accept a file path from a caller."""

import json
import os
import threading
from pathlib import Path
from typing import Dict, Optional

from loguru import logger

from ...dependencies import base_paths

# UI 命令快捷键持久化（user-custom/shortcuts.json）
# ═══════════════════════════════════════════════════════════════════════════
# Why 不走 user-custom/commands/*.md 兜底：UI 插件命令名常带冒号
# （如 quick-screenshot:quick-screenshot），写 md 时文件名安全化（: → __），
# 重启后 md 以 stem 注册成孤儿命令，快捷键落不到 UI 命令上。
# 改存名字原样的 JSON 映射，_apply_ui_command 时查表带入 shortcut。
# 注销 UI 命令时映射保留：插件重装后快捷键自动恢复。

_UI_SHORTCUTS_REL = Path("plugins/user-custom/shortcuts.json")
_shortcuts_cache: Optional[Dict[str, str]] = None


def _get_ui_shortcuts_file() -> Path:
    return base_paths.get_app_data_dir() / _UI_SHORTCUTS_REL


_shortcut_lock = threading.RLock()


def _read_shortcuts(path: Path) -> tuple[bytes | None, dict[str, str]]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, {}
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or not all(isinstance(value, str) for value in data.values()):
        raise ValueError("快捷键配置需要命令名和按键组成的映射")
    return raw, data


def load_ui_command_shortcuts() -> Dict[str, str]:
    """失败时不缓存空映射，修复文件后允许重新加载。"""
    global _shortcuts_cache
    with _shortcut_lock:
        if _shortcuts_cache is None:
            try:
                _, _shortcuts_cache = _read_shortcuts(_get_ui_shortcuts_file())
            except (OSError, ValueError) as exc:
                logger.warning(f"[Commands] 无法读取快捷键配置: {exc}")
                return {}
        return dict(_shortcuts_cache)


def update_ui_command_shortcuts(changes: dict[str, str | None], *, migrating: bool = False) -> bool:
    """一次提交整组改绑。空字符串显式禁用默认键，None 恢复默认键。"""
    import tempfile

    global _shortcuts_cache
    with _shortcut_lock:
        path = _get_ui_shortcuts_file()
        pending = None
        try:
            original, mapping = _read_shortcuts(path)
            if migrating and any(mapping.get(key) != (_shortcuts_cache or {}).get(key) for key in changes):
                _shortcuts_cache = mapping
                return False
            for key, value in changes.items():
                if not isinstance(key, str):
                    raise ValueError("命令名必须是字符串")
                if value is None:
                    mapping.pop(key, None)
                elif isinstance(value, str):
                    mapping[key] = value
                else:
                    raise ValueError("快捷键必须是字符串")
            path.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps(mapping, indent=2, ensure_ascii=False).encode("utf-8")
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                pending = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if _read_shortcuts(path)[0] != original:
                raise OSError("写入期间快捷键配置再次变化，请重试")
            os.replace(pending, path)
            pending = None
            _shortcuts_cache = mapping
            return True
        except (OSError, ValueError) as exc:
            _shortcuts_cache = None
            logger.error(f"[Commands] 快捷键配置保存失败: {exc}")
            return False
        finally:
            if pending is not None:
                try:
                    pending.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning(f"[Commands] 临时文件清理失败: {exc}")


def save_ui_command_shortcut(name: str, shortcut: str) -> bool:
    """单条写入沿用原契约，空串表示移除覆盖。"""
    return update_ui_command_shortcuts({name: shortcut or None})
