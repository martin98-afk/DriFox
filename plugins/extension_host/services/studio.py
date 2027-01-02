"""插件试制的宿主事务。仅使用当前数据根、审核版本和本机已安装清单。"""

from hashlib import sha256
import json
from pathlib import Path
import re
import runpy
from uuid import uuid4

from drifox_zero.capabilities import catalog
from drifox_zero.kernel import get_reloader_registry

from .. import builtin_reloaders
from ..dependencies import base_paths, safe_mode
from . import desktop_plugins, ui_sources

_CHOICE = Path("ui/studio-choice.json")


def _check_name(name: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name) or name.startswith("system-"):
        raise ValueError(f"不支持的插件目录名 {name!r}")


def _tree(root: Path) -> dict[Path, bytes]:
    """比对实际内容而非 mtime。拒绝链接和特殊文件，避免把试制目录之外的内容带入安装包。"""
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        raise ValueError(f"无效的插件目录 {root}")
    result = {}
    total = 0
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"不能试用含链接的插件 {rel}")
        if path.is_dir() or "__pycache__" in rel.parts or path.suffix == ".pyc":
            continue
        if not path.is_file() or ".git" in rel.parts:
            raise ValueError(f"请移除版本库或特殊文件 {rel}")
        total += path.stat().st_size
        if total > 32 * 1024 * 1024:
            raise ValueError("试用包超过 32 MiB，请先移除构建产物和非必要资源")
        result[rel] = path.read_bytes()
    return result


def _fingerprint(files: dict[Path, bytes]) -> dict[Path, bytes]:
    """非活跃项目只保留原插件的内容摘要，避免长时间持有整份文件和真实配置。"""
    return {path: sha256(data).digest() for path, data in files.items()}


def _materialize(files: dict[Path, bytes], dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=False)
    for rel, data in files.items():
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _folder(project):
    if not re.fullmatch("[0-9a-f]{32}", project):
        raise ValueError("制作记录编号无效")
    folder = base_paths.get_app_data_dir().resolve() / "plugin-studio" / project
    if folder.resolve() != folder or (folder / "work").resolve() != folder / "work":
        raise ValueError("试制目录不能是链接")
    return folder


def _target(name):
    _check_name(name)
    root = base_paths.get_app_data_dir().resolve() / "plugins"
    if root.is_symlink() or root.is_junction():
        raise ValueError("用户插件根目录不能是链接")
    return root / name


def _installed(name, baseline):
    target = _target(name)
    info = desktop_plugins.get_plugin(name)
    if not info or info.plugin_type != "user" or info.overridden_by == "system" or info.path.resolve() != target:
        raise ValueError("只能复制当前启用的用户插件")
    originals = _tree(target)
    if baseline is not None and _fingerprint(originals) != baseline:
        raise ValueError("原插件已改变，请保留当前修改并重新核对")
    return originals


def copy_installed(project, name):
    originals = _installed(name, None)
    _materialize({k: v for k, v in originals.items() if k != Path("config.json")}, _folder(project) / "work" / name)
    return _fingerprint(originals)


def check_installed(name, baseline):
    _installed(name, baseline)


def name_taken(name):
    target = _target(name)
    return bool(target.exists() or target.is_symlink() or desktop_plugins.get_plugin(name) or ui_sources.bundled_exists(name))


def _validate(source, files):
    if Path("config.json") in files:
        raise ValueError("config.json 是运行时配置，请使用清单的 config_schema")
    manifest = json.loads(files.get(Path(".drifox-plugin/plugin.json"), b"{}"))
    if manifest.get("name") != source.name or manifest.get("api_version") != 2:
        raise ValueError(".drifox-plugin/plugin.json 的 name 应与目录同名，api_version 应为 2")
    if not manifest.get("components", {}).get("ui") or Path("ui/__init__.py") not in files:
        raise ValueError("缺少 components.ui 或 ui/__init__.py")
    capabilities = manifest.get("capabilities")
    if not isinstance(capabilities, list) or catalog.unknown_declared(capabilities):
        raise ValueError("请在清单中显式声明所需的有效 capabilities，无需权限时使用 []")
    return capabilities


def trial_files(project, name, version=""):
    _check_name(name)
    folder = _folder(project)
    root = _version(folder, name, version) if version else folder / "work" / name
    files = _tree(root)
    if Path("config.json") in files:
        raise ValueError("config.json 是运行时配置，请使用清单的 config_schema")
    return files


def snapshot(project, name, version, previous=""):
    _check_name(name)
    folder = _folder(project)
    source = folder / "work" / name
    files = _tree(source)
    capabilities = _validate(source, files)
    root = _version(folder, name, version)
    if previous:
        prior = _version(folder, name, previous)
        if prior.is_dir() and _tree(prior) == files:
            root = prior
    if root.parent.name == version:
        _materialize(files, root)
    checker = ui_sources.studio_resource("plugin-creator/scripts/check_plugin_imports.py")
    problems = runpy.run_path(str(checker))["check"](root)
    if problems:
        raise ValueError("\n".join(problems[:8]))
    ui_sources.validate_trial(root)
    return root, files, capabilities


def _version(folder, name, version):
    if not re.fullmatch("[0-9a-f]{32}", version):
        raise ValueError("版本编号无效")
    root = folder / "versions" / version / name
    if root.resolve() != root:
        raise ValueError("版本目录不能是链接")
    return root


def review_trial(*, project, name, version, baseline, digest, selected, capabilities, check_access):
    """一次性确认只对应已核对的试制内容。调用方负责核对同一窗口、会话和挂载结果。"""
    baseline = None if baseline is None else dict(baseline)
    digest = dict(digest)
    capabilities = tuple(capabilities)
    used = False

    def confirm(*, current, mounted):
        nonlocal used
        if used:
            raise ValueError("请重新确认安装")
        used = True
        check_access()
        if not current():
            raise ValueError("试用版本已改变，请重新确认安装")
        if safe_mode.is_safe_mode():
            raise ValueError("请在正常模式下先成功试用插件")
        folder = _folder(project)
        target = _target(name)
        root = _version(folder, name, version)
        files = _tree(root)
        if _fingerprint(files) != digest or _tree(folder / "work" / name) != files:
            raise ValueError("源码已改变，重新加载并试用后才能安装")
        if tuple(_validate(root, files)) != capabilities:
            raise ValueError("声明已改变，请重新确认安装")
        ui_sources.validate_trial(root)
        if baseline is None and name_taken(name):
            raise ValueError("已有同名插件，请另取名称")
        if desktop_plugins.is_safe_mode() or not desktop_plugins.is_initialized():
            raise RuntimeError("插件管理器尚未就绪")
        if selected is not None:
            settings = json.loads(files[_CHOICE])
            if selected not in settings["options"]:
                raise ValueError("当前版本没有此选项")
            if settings["selected"] != selected:
                settings["selected"] = selected
                files[_CHOICE] = (json.dumps(settings, ensure_ascii=False, indent=2) + "\n").encode()
        return _commit(folder, target, files, baseline, mounted)

    return confirm


def _commit(folder, target, files, baseline, mounted):
    name = target.name
    update = baseline is not None
    target.parent.mkdir(parents=True, exist_ok=True)
    # 更新可能包含私有配置。备份和暂存文件不能留在试制项目中。
    staging = target.parent.parent / "plugin-install-staging"
    if staging.resolve() != staging:
        raise ValueError("安装暂存目录不能是链接")
    staging.mkdir(mode=0o700, exist_ok=True)
    backup = staging / ("backup-" + uuid4().hex)
    pending = staging / ("install-" + uuid4().hex)
    builtin_reloaders.register_builtin_reloaders(get_reloader_registry())
    resume = desktop_plugins.watcher_pause()
    moved = False
    try:
        if update:
            originals = _installed(name, baseline)
            config = Path("config.json")
            if config in originals:
                files[config] = originals[config]
        _materialize(files, pending)
        if update:
            _installed(name, baseline)
            target.rename(backup)
        elif name_taken(name):
            raise ValueError("已有同名插件，请另取名称")
        pending.rename(target)
        moved = True
        result = desktop_plugins.reload_plugin_targeted(name, action="updated" if update else "installed")
        if not result.get("ui") or not mounted(name):
            raise RuntimeError("正式 UI 注册失败，已撤销此次安装")
        if update:
            # 原配置已原样随正式插件落盘。试制区备份只保留可编辑源码。
            (backup / "config.json").unlink(missing_ok=True)
            backup.rename(folder / backup.name)
        return _fingerprint(files)
    except Exception, SystemExit:
        if moved:
            target.rename(pending)
        if backup.exists():
            if moved and (pending / "config.json").is_file() and not (backup / "config.json").exists():
                (pending / "config.json").rename(backup / "config.json")
            backup.rename(target)
        if moved:
            desktop_plugins.reload_plugin_targeted(name, action="updated" if update else "uninstalled")
        raise
    finally:
        resume()
