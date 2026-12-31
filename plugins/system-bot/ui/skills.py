"""与编码页共用 DriFox 技能发现入口。团队只保存引用，正文按任务读取。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from drifox_zero.sdk import use
from loguru import logger

base_resources = use("service.foundation:resources")
base_settings = use("service.foundation:settings")

PREFIX = "drifox-skill:"


def discover(workspace: str, *, refresh: bool = False) -> dict[str, dict]:
    from drifox_zero.sdk import get_local_skills

    if refresh:
        base_resources.invalidate_skills_cache()
    result = {}
    scope = None
    for skill in get_local_skills(project_dir=workspace or None):
        name = skill.get("name")
        if not isinstance(name, str) or not name:
            continue
        plugin = skill.get("plugin_name")
        source = skill.get("source")
        origin = "plugin/" + plugin if plugin else "local"
        if source:
            # 同名项目技能不可跟随 Bot 跨项目替换。
            if scope is None:
                scope = hashlib.sha256(str(Path(workspace).resolve()).encode()).hexdigest()[:16]
            origin = f"source/{source}/{scope}"
        result[f"{PREFIX}{origin}:{name}"] = skill
    return result


def catalog(workspace, references, refresh):


    preferred = set(base_settings().llm_enabled_skills.value or [])
    rows = []
    error = ""
    try:
        index = discover(workspace, refresh=refresh)
    except Exception:
        logger.exception("读取 DriFox 技能列表失败")
        index = {}
        error = "暂时无法读取 DriFox 技能，请刷新重试。"
    for key, skill in index.items():
        source = skill.get("plugin_name") or skill.get("source") or "本地"
        rows.append(
            dict(
                name=key,
                label=skill.get("qualified_name") or skill["name"],
                source="当前项目" if source == "project" else source,
                description=skill.get("description") or "",
                preferred=skill["name"] in preferred or bool(skill.get("auto_enable")),
            )
        )
    rows.sort(key=lambda item: (not item["preferred"], item["label"].casefold()))
    for key in sorted(references - index.keys()):
        if key.startswith(PREFIX):
            rows.append(dict(name=key, label=key.split(":", 2)[-1], source="当前不可用", missing=True))
    return {"skills": rows, "skillError": error}


def instructions(assigned, workspace, cache, allowed):
    keys = [key for key in assigned if key.startswith(PREFIX)]
    if not keys:
        return
    if workspace not in cache:
        try:
            cache[workspace] = discover(workspace)
        except Exception:
            logger.exception("获取 Bot 技能失败")
            cache[workspace] = {}
    for key in keys:
        skill = cache[workspace].get(key)
        if not skill or not skill.get("path"):
            continue
        # 只从本轮宿主返回的目录取文件，绝不把网页或备份中的引用拼成路径。
        folder = Path(skill["path"])
        try:
            path = folder / "SKILL.md"
            if not path.is_file():
                path = folder / "skill.md"
            content = path.read_text(encoding="utf-8-sig")
        except OSError, UnicodeError:
            logger.warning("无法读取 Bot 技能 {}", key)
            continue
        if content.startswith("---"):
            content = content.split("---", 2)[-1]
        if content.strip():
            allowed[skill["name"]] = str(folder)
            allowed[skill.get("qualified_name") or skill["name"]] = str(folder)
            yield f"## DriFox 技能 {skill['name']}\n技能目录 {folder}\n{content.strip()}"


def check_request(args, workspace, allowed):
    """skill 工具只可加载已分配的技能，调用前核对宿主实际解析的目录。"""
    name = args.get("name")
    if isinstance(name, list):
        if not name or not all(isinstance(item, str) for item in name):
            raise ValueError("请提供非空的技能名称数组")
        for item in dict.fromkeys(name):
            _check_skill(item, workspace, allowed, args.get("reference"))
    else:
        _check_skill(name, workspace, allowed, args.get("reference"))


def _check_skill(name, workspace, allowed, ref):
    from drifox_zero.sdk import load_skill

    if not isinstance(name, str) or name not in allowed or "/" in name or "\\" in name or ".." in name.split(":"):
        raise ValueError("此技能未分配给当前 Bot")
    ok, _, path = load_skill(name, project_dir=workspace)
    base = Path(allowed[name]).resolve()
    if not ok or Path(path).resolve() != base:
        raise ValueError("技能来源已变更，请刷新能力列表")
    if isinstance(ref, str) and ref.strip():
        relative = Path(ref.strip().replace("\\", "/"))
        if relative.anchor or any(
            not (p / relative).resolve().is_relative_to(base) for p in (base, base / "references")
        ):
            raise ValueError("只能读取技能目录中的文件")
