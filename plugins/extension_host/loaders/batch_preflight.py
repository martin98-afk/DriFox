"""大批保存按宿主装载顺序逐个准备。工作线程不持有插件实例，不执行入口。"""

from __future__ import annotations

import threading
from pathlib import Path
from queue import Empty, SimpleQueue

from loguru import logger


def needs_queue(groups):
    """监听按目录名遍历，提交按依赖排序。批次放不下时从首项起按提交顺序准备。"""
    from .tool_preflight import _MAX_FILES

    if len(groups) < 2:
        return False
    count = 0
    for group in groups.values():
        for component, events in group.items():
            # 服务有自己的缓存，保持普通服务对相同内容保存的快速判定。
            if component in {"services", "__manifest__", ""}:
                continue
            for kind, path in events:
                if kind != 3 and str(path).endswith(".py"):
                    count += 1
                    if count > _MAX_FILES:
                        return True
    return False


def collect(root: Path, group, components):
    """每个目标只携带少量源码路径。目录和安装产物不进编译队列。"""
    files = {}
    for component in components:
        events = group[component]
        if len(events) > 16:
            continue
        paths = set()
        for kind, filename in events:
            path = Path(filename)
            if kind != 3 and path.suffix == ".py" and path.is_relative_to(root) and ".." not in path.parts:
                paths.add(str(path))
        if paths:
            files[component] = paths
    return files


def prepare_group(name, root, components, group):
    """两条预处理路径共用装载边界。只有监听线程能根据完整事件集判定纯重复保存。"""
    from .tool_preflight import prepare_changes, prepare_runtime

    if components - {"ui", "tools", "services", "__manifest__"} and root is not None:
        try:
            prepare_runtime(root, components, group)
        except Exception as exc:
            logger.debug("[PluginHost] {} 的运行时预处理跳过，加载时重新检查: {}", name, exc)
    if "services" in components:
        from drifox_zero.distribution import bundled, root as distribution_root
        from drifox_zero.loaders import live_source

        try:
            if name in bundled():
                from .source_preflight import analyze

                paths = {Path(path) for _, path in group["services"]}
                unchanged = live_source.prepare_changes(
                    name, distribution_root() / "plugins" / name, paths, analyze=analyze
                )
            else:
                from ..managers.plugin_manager import PluginManager
                from .source_preflight import prepare_services

                plugin = PluginManager.get_instance().get_plugin(name)
                unchanged = prepare_services(plugin, group["services"])
            if unchanged and set(group) == {"services"} and all(k == 2 for k, _ in group["services"]):
                return True
        except Exception as exc:
            logger.debug("[PluginHost] {} 的源码预处理跳过，加载时重新检查: {}", name, exc)
    if "ui" in components:
        try:
            if root is None:
                from ..managers.plugin_manager import PluginManager

                root = getattr(PluginManager.get_instance().get_plugin(name), "path", None)
            prepare_changes(group["ui"], ui=True, ui_root=root / "ui" if root is not None else None)
        except Exception as exc:
            logger.debug("[PluginHost] {} 的 UI 预处理跳过，加载时重新检查: {}", name, exc)
    if "tools" in components:
        try:
            prepare_changes(group["tools"])
        except Exception as exc:
            logger.debug("[PluginHost] {} 的工具预处理跳过，加载时重新检查: {}", name, exc)
    return False


def prepare(name, root, files):
    """后台只读已筛选的目录，不持有宿主实例，也不依据合并过的提示跳过装载。"""
    from drifox_zero.distribution import bundled

    group = {}
    for part, paths in files.items():
        local = [p for p in map(Path, paths) if p.is_relative_to(root) and ".." not in p.parts and p.suffix == ".py"]
        if local:
            group[part] = [(2, str(p)) for p in sorted(local)[:16]]
    if "services" in group and name not in bundled():
        from .source_preflight import prepare_service_files

        prepare_service_files(root.resolve() / "services", {Path(path) for _, path in group.pop("services")})
    if group:
        prepare_group(name, root, set(group), group)


class BatchCompiler:
    """主线程一次只提交一个目标，避免提前编译的候选互相挤出缓存。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = None

    def submit(self, name, root, files, done):
        with self._lock:
            if self._jobs is None:
                jobs = SimpleQueue()
                threading.Thread(target=self._run, args=(jobs,), name="plugin-batch-compiler", daemon=False).start()
                self._jobs = jobs
            self._jobs.put((name, root, files, done))

    def close(self):
        # 不在 Qt 线程 join。最后一次编译完成后，由创建者关闭自己的解释器。
        with self._lock:
            if self._jobs is not None:
                self._jobs.put(None)
                self._jobs = None

    def _run(self, jobs):
        from .tool_preflight import close_compiler

        try:
            while True:
                try:
                    job = jobs.get(timeout=1)
                except Empty:
                    # 连续批次复用编译器。与提交共锁，不能在新任务刚入队时退出。
                    with self._lock:
                        if not jobs.empty():
                            continue
                        if self._jobs is jobs:
                            self._jobs = None
                        return
                if job is None:
                    return
                name, root, files, done = job
                try:
                    prepare(name, root, files)
                except Exception:
                    logger.exception("[PluginHost] {} 预处理失败，回到常规加载", name)
                finally:
                    done()
                del job, done, files
        finally:
            close_compiler()
