"""插件文件事件按最长目录前缀归属。只做路由和去重，不执行插件代码。"""

from __future__ import annotations

import os
import stat
import time
from hashlib import blake2b
from pathlib import Path

from drifox_zero.kernel import KNOWN_COMPONENTS, ROOT_FILE_COMPONENTS
from drifox_zero.loaders._source_file import read_source


# 共享静态资源只响应清单中明确指向 UI 的规则。JSON 必须逐文件声明，以免运行时写入触发刷新。
_ROOT_COMPONENTS = frozenset(ROOT_FILE_COMPONENTS.values())
_SHARED_FILES = (".py", ".json", ".qss", ".css", ".js", ".mjs", ".html", ".htm", ".svg", ".png", ".webp", ".ico")


def normalize_path(path) -> str:
    if path is None or not str(path).strip():
        return ""
    raw = str(path).replace("\\", "/")
    if not os.path.isabs(raw):
        raw = str(Path(raw).resolve()).replace("\\", "/")
    return raw.rstrip("/").lower()


class PathIndex(dict[str, str]):
    """宿主整份替换的规范化路径快照。监听线程只读，不保留插件对象。"""

    def __init__(self, plugins, epoch):
        self.paths = {plugin.name: plugin.path for plugin in plugins}
        super().__init__((normalize_path(path), name) for name, path in self.paths.items())
        self.epoch = epoch


def recover_edits(index, watch_prefixes, since_ns, watch_filter, stop):
    """仅在原生监听重连后按修改时间补投普通插件的保存。不保留常驻目录快照。"""
    from drifox_zero.distribution import bundled

    if not isinstance(index, PathIndex):
        return
    for name, path in index.paths.items():
        # 随包服务按已加载源码逐一校验。普通插件仅遍历本次监听根直接发现的副本。
        if bundled().get(name, {}).get("system_services"):
            continue
        root = Path(path)
        if normalize_path(root.parent) + "/" not in watch_prefixes or root.is_symlink() or root.is_junction():
            continue
        folders = [str(root)]
        while folders:
            if stop.is_set():
                return
            try:
                with os.scandir(folders.pop()) as entries:
                    for entry in entries:
                        if stop.is_set():
                            return
                        try:
                            if entry.is_symlink() or entry.is_junction() or not watch_filter(2, entry.path):
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                folders.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                if entry.stat(follow_symlinks=False).st_mtime_ns >= since_ns:
                                    yield 2, entry.path
                        except OSError:
                            continue  # 正在被编辑器替换，后续事件由已重建的监听接管。
            except OSError:
                continue


def partition(changes, prefixes):
    """每条路径只归一一次。逐级查父目录，未知路径单列，避免混合批次丢新插件。"""
    index = (
        prefixes if isinstance(prefixes, PathIndex) else {normalize_path(path): name for path, name in prefixes.items()}
    )
    groups = {}
    shared = {}
    unknown = []
    # 同批、同目录的普通文件共用投递列表。路径本身是插件根时仍优先匹配该插件。
    destinations = {}
    for kind, path in changes:
        absolute = normalize_path(path)
        root = absolute
        folder = ""
        if absolute not in index:
            folder = absolute.rpartition("/")[0]
            if (events := destinations.get(folder)) is not None:
                events.append((kind, path))
                continue
            root = folder
            while root and root not in index:
                root = root.rpartition("/")[0]
        if not root:
            unknown.append((kind, path))
            destinations[folder] = unknown
            continue
        relative = absolute[len(root) + 1 :]
        head, _, rest = relative.partition("/")
        component = head if head in KNOWN_COMPONENTS else ROOT_FILE_COMPONENTS.get(head)
        if component == "__manifest__" and rest not in ("", "plugin.json"):
            component = None
        if not relative:
            component = ""
        name = index[root]
        group = groups.setdefault(name, {})
        # .lsp.json 等配置保留原路由，同名目录下的 Python 实现服从显式声明。
        shared_source = head in _ROOT_COMPONENTS and rest.endswith(".py")
        if component is not None and not shared_source:
            events = group.setdefault(component, [])
            events.append((kind, path))
            # 根文件、清单和共享源码依赖具体文件名，不能共用目录路由。
            if rest and head in KNOWN_COMPONENTS and head not in _ROOT_COMPONENTS and component != "__manifest__":
                destinations[folder] = events
        elif relative.endswith(_SHARED_FILES):
            # 仅已发现插件自己的共享文件能补充路由。普通组件、清单和控制事件优先。
            if name not in shared:
                from .loaders.legacy_sdk import _helpers
                from .managers.plugin_manager import PluginManager

                plugin = PluginManager.get_instance().get_plugin(name)
                manifest = getattr(plugin, "manifest", None) or {}

                # 显式声明覆盖自动识别的包。精确文件规则仍优先于目录。
                paths = _helpers.routes(getattr(plugin, "path", None))
                declared = manifest.get("reload_paths") or {}
                paths.update(declared)
                shared[name] = (paths, declared, getattr(plugin, "components", {}))
            paths, declared, active = shared[name]
            python = relative.endswith(".py")
            routes = paths if python else declared
            exact = relative.endswith(".json")
            while relative and routes:
                if relative in routes:
                    for target in routes[relative]:
                        if (python or target == "ui") and target in KNOWN_COMPONENTS and active.get(target):
                            group.setdefault(target, []).append((kind, path))
                    break
                if exact:
                    break
                relative = relative.rpartition("/")[0]
            else:
                if shared_source and component:
                    group.setdefault(component, []).append((kind, path))
    return groups, unknown


def filter_tools(name, group, prefixes):
    """最后一个入口被删除时仍要通知卸载。辅助目录每批最多做一次 AST 检查。"""
    if "tools" not in group:
        return
    from .managers.plugin_manager import PluginManager, _has_tool_register

    pm = PluginManager.get_instance()
    plugin = pm.get_plugin(name) if hasattr(pm, "get_plugin") else None
    if plugin is not None and getattr(plugin, "components", {}).get("tools"):
        return
    root = plugin.path if plugin is not None else next((p for p, n in prefixes.items() if n == name), None)
    if root is None or not _has_tool_register(Path(root) / "tools"):
        group.pop("tools")


def file_revision(events):
    """仅在可以确认版本相同时消重，缺失文件不依据时间窗口推断。"""
    # 大规模解压不逐条 stat，也不缓存整批路径，仍按组件合并派发。
    if len(events) > 128:
        return None
    files = {}
    remaining = 4 * 1024 * 1024
    for kind, path in events:
        # 删除后可能已经出现同名替代文件，仍要让宿主重新确认组件和来源。
        if kind == 3:
            return None
        if path in files:
            continue
        try:
            info = os.lstat(path)
        except OSError:
            return None
        # 目录时间戳不反映子文件原地改写，也不能借用符号链接目标的版本。
        size = info.st_size
        if not stat.S_ISREG(info.st_mode) or size > min(remaining, 2 * 1024 * 1024):
            return None
        # 同秒等长写入、还原时间戳的同步和原地保存不能被视为重复通知。
        # 只留摘要。超过预算或读到保存中间态时，交给组件自己的正式加载检查。
        try:
            data = read_source(Path(path), size + 1)
        except OSError:
            return None
        if len(data) != size:
            return None
        remaining -= size
        digest = blake2b(data, digest_size=16).digest()
        files[path] = (info.st_ino, size, info.st_mtime_ns, info.st_ctime_ns, digest)
    return files


class RecentChanges:
    """按组件记录最近一次文件版本。安装器时间戳只覆盖加载开始前已落盘的文件。"""

    def __init__(self):
        self.revisions = {}

    def duplicate(self, key, revision, installed_at):
        if not revision:
            self.revisions.pop(key, None)
            return False
        now = time.time()
        previous = self.revisions.get(key)
        # 同次批量保存可能随后逐文件补发。仅忽略上一批已覆盖的版本，
        # 不缩小原记录，也不因重复通知不断续期。新路径、改写、删除均放行。
        if previous and 0 <= now - previous[0] < 10 and revision.items() <= previous[1].items():
            return True
        # 按最后一次实际派发顺序淘汰。久未编辑的组件不再永久占有整批文件名。
        self.revisions.pop(key, None)
        while self.revisions:
            oldest = next(iter(self.revisions))
            if len(self.revisions) < 1024 and 0 <= now - self.revisions[oldest][0] < 10:
                break
            self.revisions.pop(oldest)
        self.revisions[key] = (now, revision)
        return bool(
            installed_at
            and 0 <= now - installed_at < 10
            and (not previous or previous[0] < installed_at)
            and all(max(val[2:4]) < installed_at * 1_000_000_000 for val in revision.values())
        )
