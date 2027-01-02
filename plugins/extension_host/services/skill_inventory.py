"""插件技能设置目录。扫描和去重不依赖 GUI，目录优先级与旧桌面保持一致。"""

from functools import lru_cache
from pathlib import Path
from typing import List

from ..dependencies import base_paths
from . import _manager


@lru_cache(maxsize=1024)
def _skill_header(skill_file: Path, _signature: tuple) -> tuple[str, str]:
    """只缓存名称与说明。刷新时重新枚举目录，文件被替换或改写就重读。"""
    import yaml

    content = skill_file.read_text(encoding="utf-8")
    fallback = skill_file.parent.name
    if content.startswith("---"):
        try:
            end = content.find("---", 3)
            frontmatter = content[3:end] if end >= 0 else content[3:]
            loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
            meta = yaml.load(frontmatter, Loader=loader)
            if isinstance(meta, dict):
                name = meta.get("name")
                description = meta.get("description")
                return name if isinstance(name, str) else fallback, description if isinstance(description, str) else ""
        except (yaml.YAMLError, ValueError):
            pass
    return fallback, ""


def _parse_skill_dir(skill_dir: Path, plugin_name: str | None = None, is_system: bool = True) -> dict | None:
    for filename in ("SKILL.md", "skill.md"):
        path = skill_dir / filename
        try:
            stat = path.stat()
            name, description = _skill_header(
                path, (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
            )
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError):
            return None
        return {
            "name": name,
            "description": description,
            "plugin_name": plugin_name,
            "is_system": is_system,
            "path": str(skill_dir),
        }
    return None


def discover_skills() -> List[dict]:
    """扫描技能目录，复用未变化的 SKILL.md 元数据

    插件路径优先（带插件上下文），旧路径兜底；同名技能按路径优先级去重。
    """

    skills: List[dict] = []
    seen_names = set()

    # ---- Phase 1: PluginManager 路径（带插件上下文，最高优先级） ----
    try:
        pm = _manager()
        if pm.is_initialized():
            for item in pm.get_skills_with_plugin():
                skills_base = item["path"]
                plugin_name = item["plugin_name"]
                is_system = item["is_system"]
                if not skills_base.exists():
                    continue
                for skill_dir in skills_base.iterdir():
                    if not skill_dir.info.is_dir():
                        continue
                    if skill_dir.name.startswith("_") or skill_dir.name.startswith("."):
                        continue
                    entry = _parse_skill_dir(skill_dir, plugin_name, is_system)
                    if entry and entry["name"] not in seen_names:
                        seen_names.add(entry["name"])
                        skills.append(entry)
    except Exception:
        pass

    # ---- Phase 2: 旧路径回退（无插件上下文，按路径判定系统/用户） ----
    skills_dirs = [
        (Path(__file__).parents[2] / "qt_frontend/widgets/cards/skills", True),  # 内置
        (Path.home() / ".agents" / "skills", False),  # 用户
        (base_paths.get_app_data_dir() / "skills", False),  # 用户
    ]
    for skills_dir, is_system in skills_dirs:
        if not skills_dir.exists():
            continue
        for skill_dir in skills_dir.iterdir():
            if not skill_dir.info.is_dir():
                continue
            if skill_dir.name.startswith("_") or skill_dir.name.startswith("."):
                continue
            entry = _parse_skill_dir(skill_dir, plugin_name=None, is_system=is_system)
            if entry and entry["name"] not in seen_names:
                seen_names.add(entry["name"])
                skills.append(entry)
    return skills
