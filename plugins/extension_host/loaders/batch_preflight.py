"""大批保存按宿主装载顺序逐个准备。工作线程不持有插件实例，不执行入口。"""

from __future__ import annotations

import threading
from pathlib import Path
from queue import Empty, SimpleQueue

from loguru import logger


def needs_queue(groups):
    """监听按目录名遍历，提交按依赖排序。批次放不下时从首项起按提交顺序准备。"""
    from .tool_preflight import _MAX_BYTES, _MAX_FILES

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
                    try:
                        if Path(path).lstat().st_size > _MAX_BYTES:
                            return True
                    except OSError:
                        continue
    return False


def needs_source_queue(events):
    """复杂随包源码批次在宿主合并保存后准备，单文件仍使用监听线程快速路径。"""
    sizes = []
    for kind, path in events:
        if kind == 3 or not str(path).endswith(".py"):
            continue
        try:
            sizes.append(Path(path).lstat().st_size)
        except OSError:
            continue
    return len(sizes) > 1 and sum(sizes) >= 256 * 1024


class _Files(dict):
    # 大小由监听线程判断，Qt 线程不增加磁盘访问。
    parallel = False


def collect(root: Path, group, components):
    """每个目标只携带少量源码路径。目录和安装产物不进编译队列。"""
    from .tool_preflight import _MAX_BATCH_FILES

    files = _Files()
    for component in components:
        events = group[component]
        if len(events) > _MAX_BATCH_FILES:
            continue
        paths = set()
        for kind, filename in events:
            path = Path(filename)
            if kind != 3 and path.suffix == ".py" and path.is_relative_to(root) and ".." not in path.parts:
                paths.add(str(path))
        if paths:
            files[component] = paths
    if len(files) == 1 and set(files) <= {"ui", "tools"}:
        paths = next(iter(files.values()))
        if len(paths) == 1:
            try:
                # 两份独立的大入口最多占用现有 2 MiB 候选缓存。
                from .tool_preflight import _MAX_BATCH_BYTES

                size = Path(next(iter(paths))).lstat().st_size
                files.parallel = 16 * 1024 <= size <= _MAX_BATCH_BYTES
            except OSError:
                pass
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
                from .source_preflight import analyze, scan_imports

                paths = {Path(path) for _, path in group["services"]}
                unchanged = live_source.prepare_changes(
                    name, distribution_root() / "plugins" / name, paths, analyze=analyze, scan_imports=scan_imports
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
            from ..dependencies import frontend_compat
            ui_root = frontend_compat.pyqt5_directory(root) if root is not None else None
            prepare_changes(group["ui"], ui=True, ui_root=ui_root)
        except Exception as exc:
            logger.debug("[PluginHost] {} 的 UI 预处理跳过，加载时重新检查: {}", name, exc)
    if "tools" in components:
        try:
            prepare_changes(group["tools"])
        except Exception as exc:
            logger.debug("[PluginHost] {} 的工具预处理跳过，加载时重新检查: {}", name, exc)
    return False


def prepare(name, root, files, *, helper=None):
    """后台只读已筛选的目录，不持有宿主实例，也不依据合并过的提示跳过装载。"""
    from drifox_zero.distribution import bundled

    from .tool_preflight import _MAX_BATCH_FILES, _MAX_PENDING_BYTES

    group = {}
    remaining = _MAX_PENDING_BYTES
    count = _MAX_BATCH_FILES
    for part, paths in sorted(files.items()):
        # 随包源码由 live_source 单独核对路径、快照和批次预算。若先扣工具缓存额度，
        # 一起保存主窗口与消息视图时，第二个大模块会被迫在 Qt 线程重新解析。
        bundled_source = part == "services" and name in bundled()
        for p in sorted(map(Path, paths)):
            if not count or not p.is_relative_to(root) or ".." in p.parts or p.suffix != ".py":
                continue
            if not bundled_source:
                try:
                    size = p.lstat().st_size
                except OSError:
                    continue
                if size > remaining:
                    continue
                remaining -= size
            count -= 1
            group.setdefault(part, []).append((2, str(p)))
    if "services" in group and name not in bundled():
        from .source_preflight import prepare_service_files

        prepare_service_files(root.resolve() / "services", {Path(path) for _, path in group.pop("services")})
    if group:
        from .tool_preflight import batch_window

        # 同一目标内只并行纯编译。按原预算筛过再拆分，不执行插件，也不改变提交顺序。
        tools = group.get("tools", ())
        finished = None
        if helper is not None and len(tools) > 16:
            finished = threading.Event()
            helper.submit(name, root, {"tools": {p for _, p in tools[1::2]}}, finished.set)
            group["tools"] = tools[::2]
        try:
            with batch_window():
                prepare_group(name, root, set(group), group)
        finally:
            if finished is not None:
                finished.wait()


class BatchCompiler:
    """一个队列对应一条串行编译线程，空闲后自行回收。"""

    def __init__(self, *, parallel=True):
        self._parallel = parallel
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
        """取消排队任务及尚未派发的通知。正在运行的编译自行收尾，不阻塞 Qt。"""
        with self._lock:
            if self._jobs is not None:
                self._jobs.put(None)
                self._jobs = None

    def _run(self, jobs):
        from .tool_preflight import close_compiler

        helper = None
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
                # close 后可以立即重启。同一实例上的旧队列不能向新监听器派发结果。
                if job is None or self._jobs is not jobs:
                    return
                name, root, files, done = job
                try:
                    if self._parallel and len(files.get("tools", ())) > 16:
                        if helper is None:
                            helper = BatchCompiler(parallel=False)
                        prepare(name, root, files, helper=helper)
                    else:
                        prepare(name, root, files)
                except Exception:
                    logger.exception("[PluginHost] {} 预处理失败，回到常规加载", name)
                finally:
                    # 不持锁调用外部回调，允许重入提交。已投递的通知由宿主再核对批次。
                    if self._jobs is jobs:
                        try:
                            done()
                        except Exception:
                            logger.exception("[PluginHost] {} 预处理通知失败，继续处理后续任务", name)
                del job, done, files
        finally:
            if helper is not None:
                helper.close()
            close_compiler()
