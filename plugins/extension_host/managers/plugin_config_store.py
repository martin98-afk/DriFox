# -*- coding: utf-8 -*-
"""插件配置统一存储（E1）。

路径：<app_data_dir>/plugin_data/<plugin_name>/config.json
迁移：首次读取时若发现老路径 <app_data_dir>/plugins/<plugin_name>/config.json
存在且新路径不存在，自动迁移并写入 logger.info；与 cron-tasks 的 plugin_data
存储约定保持一致。
读取优先级：环境变量 → 存储值 → schema 默认（与 websearch 迁移前
_api_key 三级链逐点等价：env 最高、空串=清除、内置默认兜底）。
独立于主程序 Settings（插件数据不占用主程序配置文件）。
"""

from __future__ import annotations

import json
import os
import re
import threading
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache
from uuid import uuid4
from pathlib import Path
from typing import Any, Dict, Optional

from loguru import logger

from ..contracts.plugin_config import PluginConfigField, PluginConfigSchema
from ..registries.plugin_config_registry import PluginConfigRegistry

# 模块级锁：全部调用方每次 new 实例（无状态设计），实例锁无效；
# RLock 因 set_values 的 read-modify-write 需在锁内嵌套调用 _read_raw/_write_raw
_IO_LOCK = threading.RLock()

# 原子替换可能保留文件时间和长度，缓存还要比较文件身份与状态变更时间。
_READ_CACHE_MAX = 128
_read_cache: dict[Path, tuple[tuple[int, ...], dict[str, Any]]] = {}


def _version(path: Path) -> tuple[int, ...]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _read_cache_invalidate(path: Path) -> None:
    """写路径主动失效对应条目（_IO_LOCK 内调用）。"""
    _read_cache.pop(path, None)


@lru_cache(maxsize=_READ_CACHE_MAX)
def _config_paths(root: str, plugin_name: str) -> tuple[Path, Path]:
    """只复用拼接结果。目录切换、旧配置迁移和外部修改仍在每次访问时检查。"""
    base = Path(root)
    return base / "plugin_data" / plugin_name / "config.json", base / "plugins" / plugin_name / "config.json"


class PluginConfigStore:
    """按插件读写配置（无状态，可随时实例化）"""

    def _schema(self, plugin_name: str) -> Optional[PluginConfigSchema]:
        return PluginConfigRegistry.get_instance().get(plugin_name)

    # 插件名合法字符（与 plugin_manager._PLUGIN_NAME_RE 保持同一口径）
    _NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

    @classmethod
    def _safe_name(cls, plugin_name: str) -> str:
        """防路径穿越：plugin_name 参与 plugin_data/<name>/config.json 拼接。

        非法名（含分隔符 / `..` / 非字符串）一律降级为脱敏占位名，
        保证读写不会逃逸到 plugin_data/ 之外。
        """
        if isinstance(plugin_name, str) and cls._NAME_RE.match(plugin_name):
            return plugin_name
        logger.warning(f"[PluginConfigStore] 非法插件名 {plugin_name!r}，按 '__invalid__' 处理")
        return "__invalid__"

    def _paths(self, plugin_name):
        from ..dependencies import base_paths

        return _config_paths(os.fspath(base_paths.get_app_data_dir()), self._safe_name(plugin_name))

    @contextmanager
    def _transaction(self, plugin_name, *, target: Path | None = None):
        """跨进程锁覆盖读取、合并到替换的完整过程。普通缓存读取无需创建锁文件。"""
        from ..dependencies import file_transaction

        with _IO_LOCK:
            # 自定义配置目录也要在实际写入位置建目录和加锁。迁移时直接使用已解析的目标。
            path = self._path(plugin_name) if target is None else target
            path.parent.mkdir(parents=True, exist_ok=True)
            with file_transaction.exclusive(path.with_suffix(".lock")):
                yield

    def _path(self, plugin_name: str) -> Path:
        new_path, legacy_path = self._paths(plugin_name)
        # 一次性迁移：旧路径 plugins/<name>/config.json → 新路径 plugin_data/<name>/config.json
        # 与 cron-tasks 一致：所有插件配置统一落 plugin_data/<plugin_name>/ 下
        if legacy_path.exists() and not new_path.exists():
            with self._transaction(plugin_name, target=new_path):
                if legacy_path.exists() and not new_path.exists():
                    # 迁移失败应让合并写失败，不能用空配置遮住原文件。
                    legacy_path.rename(new_path)
                    logger.info(f"[PluginConfigStore] {plugin_name} 配置已迁移 plugins/ → plugin_data/")
        return new_path

    def _read_raw(self, plugin_name: str) -> Dict[str, Any]:
        return self._read_for_update(plugin_name) or {}

    def _read_for_update(self, plugin_name: str) -> dict[str, Any] | None:
        """未配置返回空字典，无法安全合并时返回 None，避免重写尚未读出的键。"""
        with _IO_LOCK:
            try:
                path = self._path(plugin_name)
                try:
                    version = _version(path)
                except FileNotFoundError, NotADirectoryError:
                    _read_cache_invalidate(path)
                    return {}
                cached = _read_cache.get(path)
                if cached is not None and cached[0] == version:
                    return cached[1].copy()

                _read_cache_invalidate(path)
                try:
                    data = json.loads(path.read_bytes())
                except json.JSONDecodeError, UnicodeDecodeError:
                    # 只有确认读到的坏文件仍在原位才隔离，临时访问错误不能移走有效配置。
                    with self._transaction(plugin_name):
                        if version != _version(path):
                            raise OSError("读取期间配置已变化，稍后重试") from None
                        backup = path.with_suffix(".json.corrupt")
                        if backup.exists():
                            backup = backup.with_name(f"{backup.name}.{uuid4().hex}")
                        path.replace(backup)
                    logger.warning(f"[PluginConfigStore] {plugin_name} 配置损坏已改名 .corrupt 保留现场")
                    return {}
                if not isinstance(data, dict):
                    raise ValueError("配置根节点必须是对象")
                _read_cache[path] = (version, data)
                if len(_read_cache) > _READ_CACHE_MAX:
                    _read_cache.pop(next(iter(_read_cache)))
                return data.copy()
            except (OSError, ValueError, RecursionError) as exc:
                logger.warning(f"[PluginConfigStore] {plugin_name} 配置读取失败: {exc}")
                return None

    def _write_raw(self, plugin_name: str, data: Dict[str, Any]) -> bool:
        """在提交事务内使用同目录独立临时文件原子替换。"""
        from ..dependencies import file_transaction

        try:
            with self._transaction(plugin_name):
                path = self._path(plugin_name)
                file_transaction.replace_bytes(path, json.dumps(data, ensure_ascii=False, indent=2).encode())
                _read_cache_invalidate(path)  # [E7-A] 写后失效，下次读按新 mtime 重读
            return True
        except Exception as e:
            logger.warning(f"[PluginConfigStore] {plugin_name} 配置写入失败: {e}")
            return False

    # ── 密钥字段（type=password）：明文落盘 ──────────
    #
    # 用户决策（2026-11-14）：不要钥匙串，插件密码一律明文存 config.json。
    # 与服务商 API Key（provider/*，仍走 SecretStore）不同，插件字段不再
    # 分流密钥库。仅保留读路径兼容：老版本写入钥匙串的值首次读取时迁回
    # JSON 并删除钥匙串条目（失败静默，无害）。

    @staticmethod
    def _secret_account(plugin_name: str, key: str) -> str:
        return f"plugin:{plugin_name}:{key}"

    def _secret_store(self):
        try:
            from ..dependencies import secret_store

            return secret_store.SecretStore()
        except Exception as e:  # noqa: BLE001 - 密钥库不可用按明文回退
            logger.warning(f"[PluginConfigStore] 密钥库不可用，password 字段回退明文: {e}")
            return None

    @staticmethod
    def _is_secret_field(field: Any) -> bool:
        return str(getattr(field, "type", "") or "") == "password"

    def _migrate_secret_back(self, plugin_name: str, key: str) -> str:
        """兼容钥匙串时代旧值：取回后写回 JSON 明文并删钥匙串条目，返回空串表示无旧值"""
        store = self._secret_store()
        if store is None or not store.available:
            return ""
        try:
            stored = store.get(self._secret_account(plugin_name, key)) or ""
        except Exception:  # noqa: BLE001 - 读失败按未配置处理
            return ""
        if not stored:
            return ""
        try:
            with self._transaction(plugin_name):
                data = self._read_for_update(plugin_name)
                if data is None:
                    return stored
                current = data.get(key)
                if isinstance(current, str) and current:
                    return current
                data[key] = stored
                if not self._write_raw(plugin_name, data):
                    return stored
        except OSError as exc:
            logger.warning(f"[PluginConfigStore] {plugin_name} 配置事务失败: {exc}")
            return stored
        try:
            store.delete(self._secret_account(plugin_name, key))
        except Exception:  # noqa: BLE001 - 删失败静默：条目已无人读取，无害
            pass
        logger.info(f"[PluginConfigStore] {plugin_name}.{key} 已从密钥库迁回明文")
        return stored

    # ── 读 ──────────────────────────────────────────────

    def get(self, plugin_name: str, key: str, default: Any = None) -> Any:
        """当前生效值：环境变量 → 存储值 → schema 默认 → 调用方兜底

        password 字段明文存 config.json；钥匙串时代的旧值首次读取时迁回。
        ``default`` 只在「无 schema 或字段未在 schema 声明」时兜底——插件作者按
        ``store.get(name, key, True)`` 写类型化默认值是常见形态（gateway-feishu
        的 require_mention 即如此），签名不收会直接 TypeError。
        """
        schema = self._schema(plugin_name)
        f = schema.get_field(key) if schema else None
        if f is not None and f.env:
            env_val = os.environ.get(f.env)
            if env_val:
                return self._normalize(f, env_val)
        raw = self._read_raw(plugin_name)
        if f is not None and self._is_secret_field(f):
            legacy = raw.get(key)
            if isinstance(legacy, str) and legacy:
                return self._normalize(f, legacy)
            stored = self._migrate_secret_back(plugin_name, key)
            if stored:
                return self._normalize(f, stored)
            return f.default
        if key in raw and raw[key] not in ("", None):
            return self._normalize(f, raw[key]) if f is not None else deepcopy(raw[key])
        return f.default if f is not None else default

    def get_all(self, plugin_name: str) -> Dict[str, Any]:
        """全部字段当前生效值（渲染卡回显用；无 schema 返回空 dict）"""
        return self.effective_values(plugin_name)

    def stored_values(self, plugin_name: str) -> Dict[str, Any]:
        """存储里的原始键值（不做 schema 归一/默认填充）。

        用途：schema 尚未注册时（插件刚装、加载时序早于 PluginManager 注册）
        仍需读出用户已写入的配置，避免消费方把「schema 缺失」误判成「未配置」。
        """
        return deepcopy(self._read_raw(plugin_name))

    def effective_values(self, plugin_name: str) -> Dict[str, Any]:
        """全部字段当前生效值，一次读盘（语义同 get：env → 存储 → schema 默认）。

        设置页状态判定（必填缺失 / 未配置）需要遍历整张 schema，逐字段调 get()
        会把同一个 config.json 读 N 遍；本方法把读盘收敛成一次。
        """
        schema = self._schema(plugin_name)
        if schema is None:
            return {}
        raw = self._read_raw(plugin_name)
        values: Dict[str, Any] = {}
        for f in schema.fields:
            env_val = os.environ.get(f.env) if f.env else None
            if env_val:
                values[f.key] = self._normalize(f, env_val)
            elif self._is_secret_field(f):
                stored = raw.get(f.key)
                if not (isinstance(stored, str) and stored):
                    stored = self._migrate_secret_back(plugin_name, f.key)
                values[f.key] = self._normalize(f, stored) if stored else f.default
            elif f.key in raw and raw[f.key] not in ("", None):
                values[f.key] = self._normalize(f, raw[f.key])
            else:
                values[f.key] = f.default
        return values

    @staticmethod
    def _normalize(f: Optional[PluginConfigField], value: Any) -> Any:
        if f is None:
            return value
        if f.type == "bool":
            if isinstance(value, bool):
                return value
            return str(value).lower() in ("1", "true", "yes", "on")
        return str(value)

    # ── 写 ──────────────────────────────────────────────

    def set_values(self, plugin_name: str, values: Dict[str, Any], *, expected=None, expected_schema=None) -> bool:
        """合并写；空串/None = 清除该键（回退默认）。只落 values 出现的键。

        password 字段与普通字段同路：一律明文落 JSON。顺手清理钥匙串时代的
        残留条目（失败静默，无害）。
        """
        schema = self._schema(plugin_name)
        try:
            with self._transaction(plugin_name):
                raw = self._read_for_update(plugin_name)
                if raw is None:
                    return False
                if expected_schema is not None and self._schema(plugin_name) is not expected_schema:
                    raise ValueError("声明已变化，请重新查询")
                # 可选的乐观并发检查与合并写入共用同一把跨进程锁。
                for key, previous in (expected or {}).items():
                    field = schema.get_field(key) if schema else None
                    if field is None or field.env or self._is_secret_field(field):
                        raise ValueError("配置项不可比较，请重新查询")
                    current = field.default if raw.get(key) in ("", None) else self._normalize(field, raw[key])
                    if type(current) is not type(previous) or current != previous:
                        raise ValueError("插件配置已变化，请重新查询")
                changed = not raw
                for key, value in values.items():
                    if value is None or value == "":
                        if key in raw:
                            del raw[key]
                            changed = True
                    else:
                        # JSON 的 true 和 1 在 Python 中相等；嵌套对象不按浅层相等跳过。
                        current = raw.get(key)
                        if type(value) in (str, bool, int) and type(current) is type(value) and current == value:
                            continue
                        raw[key] = value
                        changed = True
                if changed and not self._write_raw(plugin_name, raw):
                    return False
        except OSError as exc:
            logger.warning(f"[PluginConfigStore] {plugin_name} 配置事务失败: {exc}")
            return False

        # 只有持久化成功后才能清理旧记录。
        if schema:
            for key in values:
                if not self._is_secret_field(schema.get_field(key)):
                    continue
                store = self._secret_store()
                if store is None or not store.available:
                    break
                try:
                    store.delete(self._secret_account(plugin_name, key))
                except Exception:
                    pass
        return True

    def reset(self, plugin_name: str) -> bool:
        """删除存储文件（全部回默认）"""
        try:
            with self._transaction(plugin_name):
                path = self._path(plugin_name)
                path.unlink(missing_ok=True)
                _read_cache_invalidate(path)  # [E7-A] 删除后失效缓存条目
            return True
        except Exception as e:
            logger.warning(f"[PluginConfigStore] {plugin_name} 重置失败: {e}")
            return False

    # ── 一次性迁移 ──────────────────────────────────────

    def migrate(self, plugin_name: str, legacy_path, key_map: Dict[str, str]) -> bool:
        """旧配置文件迁移（旧键 → 新键）。

        语义：新存储文件已有内容 → 不覆盖返回 False；
        旧文件不存在 → False；迁移成功后旧文件改名 .bak。
        """
        legacy = Path(legacy_path)
        if not legacy.exists():
            return False
        try:
            data = json.loads(legacy.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"[PluginConfigStore] 迁移源解析失败 {legacy}: {e}")
            return False
        if not isinstance(data, dict):
            return False
        values = {new_key: data[old_key] for old_key, new_key in key_map.items() if data.get(old_key) not in (None, "")}
        if not values:
            return False
        try:
            with self._transaction(plugin_name):
                if not legacy.exists() or self._read_for_update(plugin_name) != {}:
                    return False
                if not self._write_raw(plugin_name, values):
                    return False
        except OSError as exc:
            logger.warning(f"[PluginConfigStore] {plugin_name} 配置迁移失败: {exc}")
            return False
        try:
            backup = legacy.with_name(legacy.name + ".bak")
            if backup.exists():
                backup = backup.with_name(f"{backup.name}.{uuid4().hex}")
            legacy.rename(backup)
        except Exception as e:
            logger.warning(f"[PluginConfigStore] 旧文件改名失败（不影响迁移结果）: {e}")
        return True
