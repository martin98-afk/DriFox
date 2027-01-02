# -*- coding: utf-8 -*-
"""
通用工具函数模块

提供应用程序使用的各种工具函数：
- 路径和资源管理
- 字体和图标配置
- 技能加载和管理
- 应用更新检查
- 异步更新检查器
- JSON 序列化/反序列化
"""
# [PERF] asyncio/httpx/requests/yaml 均为重导入（requests 95ms/httpx 75ms/asyncio 62ms），
# 且仅在各自动态检查/更新路径用到，全部延迟到使用点导入（见各函数内 import）
import os
import socket
import sys
import time
import weakref
from functools import lru_cache
from pathlib import Path

import orjson as json
import psutil
from loguru import logger
from ..infra.dispatch import Event, Worker

from . import update_proxy

# get_app_data_dir 实现已拆至 plugins.foundation.utils.app_paths（纯路径模块）：
# utils 顶层 import Settings → Qt → AppKit，无 GUI 场景（core.store）
# 经此模块取路径会被动拉起 AppKit（实测 import 期 RSS +134MB）。此处保留符号
# re-export 兼容既有 from plugins.foundation.utils.utils import get_app_data_dir 调用点。
from .app_paths import get_app_data_dir  # noqa: E402


_MIGRATED_FLAG = False  # 防止重复迁移


def _checkpoint_sqlite_db(db_path: Path):
    """对 SQLite 数据库执行 WAL 检查点，确保数据全部刷回主文件"""
    import sqlite3
    try:
        conn = sqlite3.connect(str(db_path), timeout=1)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    except Exception:
        pass


def migrate_app_data_if_needed():
    """将旧版本数据迁移到用户可写目录（仅打包版需要）

    旧路径: <安装目录>/.drifox (Program Files 等，可能权限受限)
    新路径: ~/.drifox 或 macOS: Application Support

    迁移仅在以下情况执行：
    1. 旧目录存在有效数据（app.config 或 sessions.db）
    2. 新目录不存在，或新目录存在但没有有效数据（只有 logs/ 等空壳子目录）
    """
    global _MIGRATED_FLAG
    if _MIGRATED_FLAG:
        return
    _MIGRATED_FLAG = True

    # 开发环境不需要迁移
    if not hasattr(sys, '_MEIPASS') and not getattr(sys, 'frozen', False):
        return

    import shutil

    from loguru import logger

    # 旧路径：安装目录旁（Program Files）
    old_dir = Path(sys._MEIPASS).parent / '.drifox' if hasattr(sys, '_MEIPASS') else None
    if not old_dir or not old_dir.exists():
        logger.debug(f"[迁移] 旧目录不存在，跳过迁移: {old_dir}")
        return

    # 检查旧目录是否有有效数据
    has_old_data = (old_dir / "app.config").exists() or (old_dir / "sessions.db").exists()
    if not has_old_data:
        logger.debug(f"[迁移] 旧目录无有效数据，跳过迁移: {old_dir}")
        return

    new_dir = get_app_data_dir()
    if new_dir.exists():
        # 新目录已存在：检查是否有有效数据，有则跳过，无则覆盖
        has_new_data = (new_dir / "app.config").exists() or (new_dir / "sessions.db").exists()
        if has_new_data:
            logger.info(f"[迁移] 目标目录已有数据，跳过迁移: {new_dir}")
            return
        logger.info(f"[迁移] 目标目录存在但无有效数据，准备覆盖: {new_dir}")

    # 关键：先 checkpoint SQLite 数据库，把 WAL 数据刷回主文件
    # 否则 shutil.copytree 可能只复制到不完整的 .db 文件
    for db_file in old_dir.glob("*.db"):
        logger.info(f"[迁移] 检查点: {db_file.name}")
        _checkpoint_sqlite_db(db_file)

    logger.info(f"[迁移] 复制数据: {old_dir} → {new_dir}")
    new_dir.parent.mkdir(parents=True, exist_ok=True)
    # 如果新目录存在但无有效数据，先删除再复制，避免残留旧 logs/ 等
    if new_dir.exists():
        shutil.rmtree(str(new_dir))
    shutil.copytree(str(old_dir), str(new_dir), dirs_exist_ok=False)

    # 验证迁移结果
    old_db = old_dir / "sessions.db"
    new_db = new_dir / "sessions.db"
    if old_db.exists() and new_db.exists():
        logger.info(f"[迁移] sessions.db: {old_db.stat().st_size} → {new_db.stat().st_size} bytes")
    elif new_db.exists():
        logger.info("[迁移] sessions.db 复制完成")
    else:
        logger.warning("[迁移] sessions.db 未找到，数据可能是空的")


def resource_path(relative_path) -> str:
    """获取打包后资源文件的绝对路径"""
    if hasattr(sys, "_MEIPASS"):
        # 如果是打包后的环境
        base_path = sys._MEIPASS
    else:
        # 开发环境，直接使用当前路径
        base_path = os.path.abspath(".")

    return os.path.join(base_path, relative_path)




def get_local_skills(project_dir: str | None = None) -> list:
    """获取本地技能列表，支持多个搜索路径

    搜索路径优先级：
    - 已启用插件的 skills/ 目录（PluginManager）
    - 插件贡献的动态技能源（ContributionRegistry skill_source，仅 project_dir 非空时求值）
    - 回退至本插件的 skills 和 .opencode/skills、应用数据目录的 skills、~/.agents/skills

    返回字段：
    - name: 技能名称（无前缀，用于 load_skill 内部查找）
    - qualified_name: 完整名称（用户插件含 plugin: 前缀，用于列表展示）
    - description: 技能描述
    - display_name: 可选的技能展示名，不改变调用名称
    - short_description: 可选的对话清单短说明，不替换检索使用的详细描述
    - plugin_name: 所属插件名（非插件来源为 None）
    - is_system: 是否为系统插件技能
    """
    # 性能优化：基于 mtime + 文件数的缓存
    # 每次 get_local_skills() 都要遍历所有 skill 目录 + 读 SKILL.md + YAML 解析，
    # 在用户每次 /skill 命令时被调用一次，单次 30+ ms。新增/编辑/删除 skill 文件会改
    # mtime，自动失效；插件启用状态变化会改 PluginManager 内目录 mtime，同样失效。
    # 如需手动失效（极少见），调用 invalidate_skills_cache()。
    global _skills_cache, _skills_cache_key
    cache_key = _compute_skills_cache_key(project_dir)
    if _skills_cache is not None and _skills_cache_key == cache_key:
        return _skills_cache

    results = []
    seen = set()

    # ---- Phase 1: PluginManager 路径（带插件上下文） ----
    try:
        from ..dependencies import extensions_manager
        pm = extensions_manager()
        if pm.is_initialized():
            for item in pm.get_skills_with_plugin():
                skills_base = item["path"]
                plugin_name = item["plugin_name"]
                is_system = item["is_system"]

                for entry in _directory_skills(skills_base, plugin_name, is_system):
                    if entry["name"] not in seen:
                        seen.add(entry["name"])
                        results.append(entry)
    except (ImportError, Exception):
        pass

    # ---- Phase 1.5: 插件贡献的动态技能源（能力池 skill_source） ----
    if project_dir:
        try:
            from ..dependencies import contribution_registry

            contrib_wd = Path(project_dir)
            for c_plugin, c_name, c_entry in contribution_registry.ContributionRegistry.get_instance().iter_skill_sources():
                c_provider = c_entry.get("provider")
                if c_provider is None:
                    continue
                try:
                    c_items = c_provider(contrib_wd) or []
                except Exception as e:
                    import logging
                    logging.getLogger(__name__).warning(
                        f"[Skills] 贡献技能源 {c_plugin}/{c_name} 求值失败: {e}"
                    )
                    continue
                for c_item in c_items:
                    if not isinstance(c_item, dict) or not c_item.get("name"):
                        continue
                    if c_item["name"] in seen:
                        continue
                    seen.add(c_item["name"])
                    c_qualified = c_item.get("qualified_name") or c_item["name"]
                    results.append(
                        {
                            "name": c_item["name"],
                            "qualified_name": c_qualified,
                            **{
                                k: c_item[k].strip()
                                for k in ("display_name", "short_description")
                                if isinstance(c_item.get(k), str) and c_item[k].strip()
                            },
                            "description": c_item.get("description", ""),
                            "plugin_name": None,
                            "is_system": False,
                            "path": str(c_item.get("path", "")),
                            "source": c_item.get("source") or c_plugin,
                            "auto_enable": bool(c_item.get("auto_enable", False)),
                        }
                    )
        except ImportError:
            pass

    # ---- Phase 2: 旧路径回退（无插件上下文） ----
    fallback_dirs = [
        Path(__file__).parent.parent / "skills",
        Path(__file__).parent.parent / ".opencode" / "skills",
        get_app_data_dir() / "skills",
        Path.home() / ".agents" / "skills",
    ]

    for skills_base in fallback_dirs:
        for entry in _directory_skills(skills_base, None, True):
            if entry["name"] not in seen:
                seen.add(entry["name"])
                results.append(entry)

    # 写入缓存后再返回
    _skills_cache = results
    _skills_cache_key = cache_key
    return results


# ========== Skills 缓存（性能优化：避免每次 /skill 命令都重读所有 SKILL.md）==========
_skills_cache: list | None = None
_skills_cache_key: tuple = ()
# key 计算的二级 TTL 缓存（见 _compute_skills_cache_key docstring）
# Windows + 杀软环境实测：单次目录枚举 ~26ms、单次 stat ~6ms，一轮 key
# 扫描 250~530ms（主线程阻塞）。故放到 30s，即时感知改由
# invalidate_skills_cache() 承担（plugins/builtin_reloaders.py 插件变更时已调），
# TTL 只作「外部直接改文件」的兜底轮询窗口。
_SKILLS_KEY_TTL = 30.0  # 秒
_skills_key_cache: tuple | None = None
_skills_key_cached_at: float = 0.0
# [E7-I] 动态源签名段同窗口 TTL 缓存（原每次现算 iterdir+stat）。单槽
# (project_dir, contrib_parts)，project_dir 变化即重算；即时感知由
# invalidate_skills_cache 承担（插件变更钩子已接）；TTL 窗口内手动放进
# watched_dirs 的新技能最长 30s 不可见（用户已接受的折衷）。
_contrib_key_cache: tuple | None = None
_contrib_key_cached_at: float = 0.0


def _compute_skills_cache_key(project_dir: str | None = None) -> tuple:
    """计算 skills 缓存 key：(project_dir, 动态源签名, 扫描目录数, 文件数, max_mtime, total_size)

    project_dir 纳入 key：多标签页开不同项目时，动态技能源按项目求值，切项目自动失效。
    动态源签名：每个 skill_source 的 watched_dirs 内技能文件的
    (目录存在数, 文件数, max_mtime)，与静态部分共用 30s TTL 窗口（[E7-I]），
    窗口内手动放入文件靠 invalidate_skills_cache 即时生效。
    """
    global _skills_key_cache, _skills_key_cached_at, _contrib_key_cache, _contrib_key_cached_at
    now = time.monotonic()

    # ---- 动态源签名：同窗口 TTL 缓存（[E7-I]）----
    proj_key = project_dir or ""
    if (
        _contrib_key_cache is not None
        and _contrib_key_cache[0] == proj_key
        and now - _contrib_key_cached_at < _SKILLS_KEY_TTL
    ):
        contrib_parts = list(_contrib_key_cache[1])
    else:
        contrib_parts = _scan_contrib_parts(project_dir)
        _contrib_key_cache = (proj_key, tuple(contrib_parts))
        _contrib_key_cached_at = now

    # ---- 静态部分：二级 TTL 缓存 ----
    if _skills_key_cache is not None and now - _skills_key_cached_at < _SKILLS_KEY_TTL:
        return (project_dir or "", tuple(contrib_parts), *_skills_key_cache)

    scan_dirs: list[Path] = []

    try:
        from ..dependencies import extensions_manager
        pm = extensions_manager()
        if pm.is_initialized():
            for item in pm.get_skills_with_plugin():
                p = item.get("path")
                if p and Path(p).exists():
                    scan_dirs.append(Path(p))
    except (ImportError, Exception):
        pass

    scan_dirs.extend([
        Path(__file__).parent.parent / "skills",
        Path(__file__).parent.parent / ".opencode" / "skills",
        get_app_data_dir() / "skills",
        Path.home() / ".agents" / "skills",
    ])

    file_count = 0
    max_mtime = 0.0
    total_size = 0
    for skills_base in scan_dirs:
        if not skills_base.exists():
            continue
        try:
            for skill_dir in skills_base.iterdir():
                if not skill_dir.info.is_dir():
                    continue
                if skill_dir.name.startswith("_") or skill_dir.name.startswith("."):
                    continue
                for fname in ("SKILL.md", "skill.md"):
                    f = skill_dir / fname
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    file_count += 1
                    if st.st_mtime > max_mtime:
                        max_mtime = st.st_mtime
                    total_size += st.st_size
                    break
        except OSError:
            pass

    key = (file_count, max_mtime, total_size)
    _skills_key_cache = key
    _skills_key_cached_at = now
    return (project_dir or "", tuple(contrib_parts), *key)


def _scan_contrib_parts(project_dir: str | None) -> list[tuple]:
    """动态源签名现算（原 _compute_skills_cache_key 内联段，逻辑原样搬移）。"""
    contrib_parts: list[tuple] = []
    if not project_dir:
        return contrib_parts
    try:
        from ..dependencies import contribution_registry

        wd = Path(project_dir)
        for c_plugin, c_name, c_entry in contribution_registry.ContributionRegistry.get_instance().iter_skill_sources():
            wf = c_entry.get("watched_dirs")
            c_dirs: list[Path] = []
            if wf is not None:
                try:
                    c_dirs = [Path(d) for d in (wf(wd) or [])]
                except Exception:
                    c_dirs = []
            c_exists = 0
            c_files = 0
            c_mtime = 0.0
            for c_base in c_dirs:
                if not c_base.exists():
                    continue
                c_exists += 1
                try:
                    for c_skill in c_base.iterdir():
                        if not c_skill.info.is_dir():
                            continue
                        if c_skill.name.startswith(("_", ".")):
                            continue
                        for c_fname in ("SKILL.md", "skill.md"):
                            c_f = c_skill / c_fname
                            try:
                                st = c_f.stat()
                            except OSError:
                                continue
                            c_files += 1
                            c_mtime = max(c_mtime, st.st_mtime)
                            break
                except OSError:
                    pass
            contrib_parts.append((c_plugin, c_name, c_exists, c_files, c_mtime))
    except ImportError:
        contrib_parts.append(("contrib", "unavailable"))
    return contrib_parts


def invalidate_skills_cache() -> None:
    """手动失效 skills 缓存。插件启用/禁用后如需立即生效可调用。"""
    global _skills_cache, _skills_cache_key, _skills_key_cache, _contrib_key_cache
    _skills_cache = None
    _skills_cache_key = ()
    _skills_key_cache = None
    _contrib_key_cache = None


def _directory_skills(base: Path, plugin_name: str | None, is_system: bool):
    """目录枚举已给出子项的实际名称。只解析一次共同父路径，链接单独跟随。"""
    if not base.exists():
        return
    parent = base.resolve()
    for folder in base.iterdir():
        if folder.name.startswith(("_", ".")) or not folder.info.is_dir():
            continue
        entry = _parse_skill_dir(folder, plugin_name, is_system, parent=parent)
        if entry is not None:
            yield entry


@lru_cache(maxsize=512)
def _skill_fields(header: str, fallback: str) -> tuple:
    """按实际头部复用 YAML 解析，不缓存正文、路径、插件归属和项目动态源。"""
    import yaml

    meta = yaml.safe_load(header)
    if not isinstance(meta, dict):
        return fallback, "", None, None
    metadata = meta.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    brief = meta.get("short_description") or metadata.get("short-description")
    title = meta.get("display_name") or metadata.get("display-name")
    return (
        meta.get("name", fallback),
        meta.get("description", ""),
        brief if isinstance(brief, str) else None,
        title if isinstance(title, str) else None,
    )


def _parse_skill_dir(
    skill_dir: Path, plugin_name: str | None = None, is_system: bool = True, *, parent: Path | None = None
) -> dict | None:
    """解析技能目录，返回技能信息字典"""
    skill_file = skill_dir / "SKILL.md"
    if not skill_file.exists():
        skill_file = skill_dir / "skill.md"
        if not skill_file.exists():
            return None

    content = skill_file.read_text(encoding="utf-8")
    name = skill_dir.name
    description = ""
    brief = title = None

    # 解析 frontmatter
    if content.startswith("---"):
        try:
            end = content.find("---", 3)
            header = content[3:end] if end >= 0 else content[3:]
            # 超长头部和缺结束符的大文件不进入缓存，避免持有整份技能文档。
            parse = _skill_fields if end >= 0 and len(header) <= 2048 else _skill_fields.__wrapped__
            name, description, brief, title = parse(header, skill_dir.name)
            if not isinstance(name, str) or not isinstance(description, str):
                # 非标准 YAML 可能返回可变列表或字典，不能在不同项目之间共享。
                from copy import deepcopy

                name, description = deepcopy((name, description))
        except Exception:
            pass

    # 用户插件技能加命名空间前缀
    if plugin_name and not is_system:
        qualified_name = f"{plugin_name}:{name}"
    else:
        qualified_name = name

    if parent is None or skill_dir.info.is_symlink() or skill_dir.is_junction():
        resolved = skill_dir.resolve()
    else:
        resolved = parent / skill_dir.name

    return {
        "name": name,
        "qualified_name": qualified_name,
        "description": description,
        **({"display_name": title.strip()} if title and title.strip() else {}),
        **({"short_description": brief.strip()} if isinstance(brief, str) and brief.strip() else {}),
        "plugin_name": plugin_name,
        "is_system": is_system,
        "path": str(resolved),
    }


def get_skill_by_name(name: str, project_dir: str | None = None) -> dict | None:
    """根据名称获取技能信息（project_dir 非空时含贡献动态技能源）

    支持两种匹配：
    1. skill["name"] — frontmatter 中定义的 name（主匹配）
    2. skill["path"] 的文件夹名 — 技能文件夹名（回退匹配）
    """
    skills = get_local_skills(project_dir)
    # 第一轮：按 frontmatter name 精确匹配
    for skill in skills:
        if skill["name"] == name:
            return skill
    # 第二轮：按文件夹名回退匹配（处理用文件夹名调用技能的场景）
    for skill in skills:
        folder_name = Path(skill.get("path", "")).name
        if folder_name == name:
            return skill
    return None


def _plugin_skill_paths(name: str, owner: str | None) -> list[Path]:
    """只使用通过插件和组件开关的技能源。带命名空间时也保留别名解析。"""
    from ..dependencies import extensions_manager

    pm = extensions_manager()
    if not pm.is_initialized():
        return []
    sources = pm.get_skills_with_plugin()
    if not owner:
        return [item["path"] / name / "SKILL.md" for item in reversed(sources)]
    if not name or Path(name).name != name or name in (".", ".."):
        return []
    for item in sources:
        if item["plugin_name"] != owner:
            continue
        base = item["path"]
        direct = base / name / "SKILL.md"
        if direct.is_file():
            return [direct]
        for skill in _directory_skills(base, owner, item["is_system"]):
            folder = Path(skill["path"])
            if name in (skill["name"], folder.name):
                return [folder / "SKILL.md", folder / "skill.md"]
    return []


def load_skill(name: str, project_dir: str | None = None) -> tuple[bool, str, str]:
    """加载指定技能，返回 (成功, 内容, 工作目录)

    支持两种名称格式：
    - "skillname" — 按名称在所有路径中查找
    - "plugin:skillname" — 限定到指定插件

    Args:
        name: 技能名称（可选带 plugin: 前缀）
        project_dir: 项目目录（非空时含贡献动态技能源）

    Returns:
        (成功标志, 内容或错误信息, 技能工作目录路径)
    """
    # 解析命名空间前缀
    raw_name = name
    target_plugin = None
    if ":" in name:
        target_plugin, _, skill_name = name.partition(":")
        name = skill_name

    # 指定命名空间时，不允许同名的本地技能代替已禁用的插件。
    search_paths = [] if target_plugin else [
        Path(__file__).parent.parent / "skills" / name / "SKILL.md",
        Path(__file__).parent.parent / ".opencode" / "skills" / name / "SKILL.md",
        get_app_data_dir() / "skills" / name / "SKILL.md",
        Path.home() / ".agents" / "skills" / name / "SKILL.md",
    ]

    try:
        search_paths[:0] = _plugin_skill_paths(name, target_plugin)
    except Exception as exc:
        logger.debug(f"查找插件技能失败 {raw_name}: {exc}")

    found_path = None
    for path in search_paths:
        if path.exists():
            found_path = path
            break

    # 回退：按 frontmatter name 查找（处理 name ≠ 文件夹名的场景）
    if not found_path and not target_plugin:
        skill_info = get_skill_by_name(name, project_dir)
        if skill_info:
            skill_dir = Path(skill_info["path"])
            for fname in ("SKILL.md", "skill.md"):
                p = skill_dir / fname
                if p.exists():
                    found_path = p
                    break

    if not found_path:
        return (False, f"Skill not found: {raw_name}", "")

    content = found_path.read_text(encoding="utf-8")
    # 去除 frontmatter
    content = content.split("---", 2)[-1].strip()
    workspace = str(found_path.parent.resolve())

    return (True, content, workspace)






def serialize_for_json(obj, large_list_threshold=1000):
    """递归将对象转换为 JSON 可序列化格式"""
    if isinstance(obj, dict):
        return {k: serialize_for_json(v) for k, v in obj.items()}
    elif hasattr(obj, "serialize") and callable(getattr(obj, "serialize")):
        try:
            return obj.serialize()
        except Exception:
            return str(obj)
    else:
        # 其他类型：尝试转为字符串
        try:
            # 归档前的兼容性校验也要分批。保留列表层级、原编码器和整列失败语义，
            # 不为逐条写入的消息临时分配一份完整会话。自定义容器仍走原始入口。
            if type(obj) is list and len(obj) > 32:
                for start in range(0, len(obj), 32):
                    json.dumps(obj[start : start + 32])
            else:
                json.dumps(obj)
            return obj
        except (TypeError, ValueError):
            return None


def deserialize_from_json(obj):
    if isinstance(obj, dict):
        return {k: deserialize_from_json(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [deserialize_from_json(v) for v in obj]
    else:
        return obj


class DownloadThread(Worker):
    progress_signal = Event()  # 进度信号
    finished_signal = Event()  # 完成信号（返回文件路径）
    error_signal = Event()  # 错误信号
    canceled_signal = Event()  # 取消信号（新增）

    def __init__(self, url, file_path, token):
        super().__init__()
        self.url = url
        self.file_path = file_path
        self.headers = {"Authorization": token} if token else {}
        self.is_canceled = False  # 兼容直接设置取消标志的历史调用
        import threading

        self._transport_lock = threading.Lock()
        self._transport_loop = None
        self._transport_task = None

    def _cancelled(self):
        return self.is_canceled or self.isInterruptionRequested()

    def requestInterruption(self):
        # UI 仅写取消标志、唤醒下载线程上的异步传输，不在 UI 线程关闭 socket 或等待线程。
        self.is_canceled = True
        super().requestInterruption()
        lock = getattr(self, "_transport_lock", None)
        if lock is None:
            return  # 热更前已启动的旧下载仍可通过协作式取消收口。
        with lock:
            loop, task = self._transport_loop, self._transport_task
            if loop is not None and task is not None:
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:
                    pass  # 传输已经退出，由终态回调收口

    async def _download(self, response):
        import tempfile

        response.raise_for_status()
        # 解压响应时，压缩传输的 Content-Length 不能与写盘字节数直接比较。
        encoding = response.headers.get("content-encoding", "").lower()
        length = response.headers.get("content-length") if encoding in ("", "identity") else None
        total = int(length) if length is not None else None
        expected = getattr(self, "expected_size", None)
        target = Path(self.file_path)
        downloaded, last = 0, -1
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".part", delete_on_close=False) as stream:
            async for chunk in response.aiter_bytes(chunk_size=128 * 1024):
                if self._cancelled():
                    return False
                if not chunk:
                    continue
                stream.write(chunk)
                downloaded += len(chunk)
                if size := expected or total:
                    progress = min(99, downloaded * 100 // size)
                    if progress > last:
                        self.progress_signal.emit(progress)
                        last = progress
            if self._cancelled():
                return False
            if not downloaded or any(n is not None and downloaded != n for n in (total, expected)):
                raise OSError("安装包大小与预期不符，请重新下载")
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            if self._cancelled():
                return False
            os.replace(stream.name, target)
        return True

    async def _transfer(self):
        import asyncio
        import httpx

        with self._transport_lock:
            self._transport_loop = asyncio.get_running_loop()
            self._transport_task = asyncio.current_task()
        try:
            if self._cancelled():
                return False
            # AsyncClient 可在等响应头、分块、连接超时时真正取消，而非等下一大块到来。
            # 代理配置、GitHub 下载跳转及 TLS 校验沿用更新检查链。
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True, **update_proxy.httpx_kwargs()) as client:
                async with client.stream("GET", self.url, headers=self.headers) as response:
                    return await self._download(response)
        finally:
            with self._transport_lock:
                self._transport_loop = self._transport_task = None

    def run(self):
        import asyncio

        try:
            if self._cancelled():
                self.canceled_signal.emit()
                return
            downloaded = asyncio.run(self._transfer())
            if downloaded and not self._cancelled():
                self.progress_signal.emit(100)
                self.finished_signal.emit(self.file_path)
            else:
                self.canceled_signal.emit()
        except asyncio.CancelledError:
            self.canceled_signal.emit()
        except Exception as exc:
            if self._cancelled():
                self.canceled_signal.emit()
            else:
                self.error_signal.emit(str(exc))


class AsyncUpdateChecker(Worker):
    check_finished = Event()  # 返回 latest_release 或 None
    error = Event()

    def __init__(self, parent=None):
        super().__init__()
        # 使用 weakref 避免循环引用导致 parent 被删除后仍持有引用
        self._parent_ref = weakref.ref(parent) if parent else None
        # True 时检查 Beta 预览版：拉 releases 列表（含 prerelease）而非 latest
        self.allow_beta = False

    @property
    def repo(self):
        if self._parent_ref is not None:
            p = self._parent_ref()
            if p is not None:
                return p.repo
        return getattr(self, '_repo', None)

    @repo.setter
    def repo(self, value):
        self._repo = value

    @property
    def platform(self):
        if self._parent_ref is not None:
            p = self._parent_ref()
            if p is not None:
                return p.platform
        return getattr(self, '_platform', None)

    @platform.setter
    def platform(self, value):
        self._platform = value

    @property
    def token(self):
        if self._parent_ref is not None:
            p = self._parent_ref()
            if p is not None:
                return p.token
        return getattr(self, '_token', None)

    @token.setter
    def token(self, value):
        self._token = value

    async def fetch_github(self):
        import asyncio

        return await asyncio.to_thread(self._fetch_github)

    def _fetch_github(self):
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"
        }
        headers = headers | {"Authorization": f"token {self.token}"} if self.token else headers
        # Beta 模式拉列表取最新（含 prerelease）；latest 接口恒不返回预发布版
        if self.allow_beta:
            url = f"https://api.github.com/repos/{self.repo}/releases?per_page=10"
        else:
            url = f"https://api.github.com/repos/{self.repo}/releases/latest"
        import httpx  # [PERF] 延迟导入：仅更新检查路径需要

        # 检查更新始终直连 API 域（加速前缀只作用于下载）；
        # 但 direct/prefix 模式需显式 trust_env=False 以屏蔽环境变量代理
        with httpx.Client(timeout=10.0, **update_proxy.httpx_kwargs()) as client:
            resp = client.get(url, headers=headers)
            if resp.status_code == 200:
                release = self._pick_release(resp.json())
                # 惰性格式化：release 是完整 release 对象（含 body 全文，实测单条
                # repr 16KB+），f-string 会在调用前就把它整个展开成字符串，
                # 即使 DEBUG 未开启也照付这份成本。
                logger.debug("GitHub API 响应: {}", release)
                return release
            if resp.status_code in (403, 429) and "rate limit" in resp.text.lower():
                # 限流与一般失败区分提示：匿名配额 60 次/小时/IP，易被共享出口耗尽
                logger.debug("GitHub API 响应: {}", resp.text)
                self.error.emit("GitHub API 限流（未配置 token 时 60 次/小时），请稍后重试或配置 GitHub token")
                return None
            logger.debug("GitHub API 响应: {}", resp.text)
            self.error.emit(f"GitHub API 请求失败：{resp.status_code}")
            return None

    @staticmethod
    def _pick_release(data):
        """从 API 响应选目标 release：latest 接口返回单对象原样透传；
        列表接口（allow_beta）按序取第一个非 draft 项（含 prerelease）"""
        if isinstance(data, dict):
            return data
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and not item.get("draft"):
                    return item
        return None

    async def fetch_gitcode(self):
        import asyncio

        return await asyncio.to_thread(self._fetch_gitcode)

    def _fetch_gitcode(self):
        headers = {"Authorization": self.token} if self.token else {}
        # Beta 模式拉列表取最新（含 prerelease）；latest 接口恒不返回预发布版
        if self.allow_beta:
            url = f"https://gitcode.com/api/v5/repos/{self.repo}/releases?per_page=10"
        else:
            url = f"https://gitcode.com/api/v5/repos/{self.repo}/releases/latest"
        import httpx  # [PERF] 延迟导入

        with httpx.Client(timeout=10.0, **update_proxy.httpx_kwargs()) as client:
            resp = client.get(url, headers=headers)
            if resp.status_code == 200:
                return self._pick_release(resp.json())
            else:
                self.error.emit(f"Gitcode API 请求失败：{resp.status_code}")
                return None

    def run(self):
        # 已在独立 Worker 中，单次检查复用同步传输栈，无需再创建事件循环。
        result = None
        try:
            if self.platform == "github":
                result = self._fetch_github()
            elif self.platform == "gitcode":
                result = self._fetch_gitcode()
            else:
                self.error.emit("不支持的平台")
        except Exception as e:
            self.error.emit(str(e))
        finally:
            self.check_finished.emit(result)


def resolve_path(workdir, path: str) -> Path:
    """解析相对路径为绝对路径（从 plugins/tool_backend/toolkit/file_tools.py 迁移，工具插件化后主程序内部使用）

    Args:
        workdir: 工作目录（Path）
        path: 要解析的路径
    Returns:
        解析后的绝对路径（解析失败回退 workdir）
    """
    if not path:
        return Path(workdir)
    try:
        expanded = os.path.expandvars(path)
        if expanded != path:
            path = expanded
        p = Path(path)
        if p.is_absolute():
            return p.resolve()
        return (Path(workdir) / p).resolve()
    except (ValueError, OSError, RuntimeError) as e:
        logger.warning(f"[resolve_path] Failed to resolve path {path}: {e}")
        return Path(workdir)
