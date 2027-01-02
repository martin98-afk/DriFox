"""监听线程预编译工具、运行时入口和 UI 源文件。加载器复读源码，按当前权限检查入口。"""

from __future__ import annotations

import marshal
import stat
import sys
import threading
import time
import zlib
from contextlib import contextmanager
from pathlib import Path
from types import CodeType
from typing import NamedTuple

from loguru import logger

from drifox_zero.loaders import _ast_guard
from drifox_zero.loaders._source_file import read_source

_MIN_ENTRY_BYTES = 4096
_ISOLATED_CHILD_BYTES = 32 * 1024
_MAX_FILES = 8
_MAX_BYTES = 256 * 1024
_MAX_EVENTS = _MAX_FILES * 2
_MAX_BATCH_FILES = 64
_MAX_BATCH_BYTES = 1024 * 1024
_MAX_PENDING_BYTES = _MAX_BYTES * _MAX_FILES
_MAX_AGE = 10.0
_MAX_PANEL_BYTES = 512 * 1024
_PANEL_AGE = 90.0
_compiler = threading.local()


def _use_process():
    # Windows 和 macOS 的启动抓栈与子解释器并行编译时都出现过堆损坏。
    # 复用打包版的进程边界，避免 sys._current_frames() 接触另一个解释器的活动帧。
    return sys.platform in ("win32", "darwin") or getattr(sys, "frozen", False)


def _compile_bytes(raw, filename, optimize):
    # 传给独立解释器的函数不引用宿主全局变量。只编译源码，不执行或导入插件。
    import marshal

    try:
        return marshal.dumps(compile(raw, filename, "exec", dont_inherit=True, optimize=optimize))
    except SyntaxError:
        # 自定义源码编码可能只在宿主解释器注册。交回原加载路径获取准确诊断。
        return None


def close_compiler() -> None:
    """仅由创建编译器的监听线程调用，空闲或停止监听时释放。"""
    instance = getattr(_compiler, "instance", None)
    if instance is not None:
        _compiler.instance = None
        try:
            instance.close()
        except Exception as exc:
            logger.debug("[PluginHost] 关闭预编译器失败: {}", exc)


def _compiler_handlers():
    from .source_preflight import _analyze_in_worker, _imports_in_worker, _service_in_worker

    handlers = (_analyze_in_worker, _imports_in_worker, _service_in_worker, _compile_bytes, _entry_data)
    return {fn.__name__: fn for fn in handlers}


def _mac_source_compiler(child):
    """源码版只需一个已继承的连接，不要在编译进程中重新导入桌面入口。"""
    import subprocess

    class CompilerProcess(subprocess.Popen):
        def is_alive(self):
            return self.poll() is None

        def join(self, timeout):
            try:
                self.wait(timeout)
            except subprocess.TimeoutExpired:
                pass  # 保持 Process.join 语义，超时由上层统一回收。

    # -I 排除当前目录和环境注入，两个导入根取自已加载的宿主与引擎。目标源码只走原管道。
    program = (
        "import sys,os; from multiprocessing.connection import Connection; "
        "fd=int(sys.argv[3]); os.set_inheritable(fd,False); sys.path[:0]=sys.argv[1:3]; "
        "from plugins.extension_host.loaders.tool_preflight import _analyzer; _analyzer(Connection(fd))"
    )
    root = Path(__file__).resolve().parents[3]
    engine = Path(_ast_guard.__file__).resolve().parents[2]
    fd = child.fileno()
    return CompilerProcess(
        [sys.executable, "-I", *(["-O"] * sys.flags.optimize), "-c", program, str(root), str(engine), str(fd)],
        pass_fds=(fd,),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )


class _FrozenCompiler:
    """Windows、macOS 源码版和打包版共用的编译进程。只接收固定的分析任务。"""

    def __init__(self):
        import multiprocessing

        context = multiprocessing.get_context("spawn")
        self.pipe, child = context.Pipe()
        self._ready = False
        try:
            if sys.platform == "darwin" and not getattr(sys, "frozen", False):
                self.process = _mac_source_compiler(child)
            else:
                self.process = context.Process(target=_analyzer, args=(child,), name="source-analysis", daemon=True)
                self.process.start()
        except BaseException:
            self.pipe.close()
            raise
        finally:
            child.close()

    def call(self, fn, *args):
        if _compiler_handlers().get(fn.__name__) is not fn:
            raise ValueError("未知的预处理入口")
        # 大于管道缓冲的源码会阻塞 send_bytes，进程启动失败时连后面的 poll 都走不到。
        if not self._ready:
            deadline = time.monotonic() + 5
            while not self.pipe.poll(0.05):
                if not self.process.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("预编译进程启动失败或超时")
            if self.pipe.recv_bytes(16) != b"ready":
                raise RuntimeError("预编译进程未就绪")
            self._ready = True
        if not self.process.is_alive():
            raise RuntimeError("预编译进程已退出")
        self.pipe.send_bytes(marshal.dumps((fn.__name__, args)))
        if not self.pipe.poll(5):
            raise TimeoutError("预处理超时")
        payload = self.pipe.recv_bytes(32 * 1024 * 1024)
        return payload or None

    def close(self):
        self.pipe.close()
        self.process.join(0.25)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(1)


def warm_frozen_compiler(*, startup: bool = False):
    """首窗与随包服务编辑复用原编译进程。源码版仅在启动本就需要独立进程的平台预启。"""
    if (
        not (getattr(sys, "frozen", False) or (startup and _use_process()))
        or threading.current_thread() is threading.main_thread()
        or getattr(_compiler, "instance", None) is not None
    ):
        return
    try:
        _compiler.instance = _FrozenCompiler()
        _compiler.expires = time.monotonic() + _MAX_AGE
    except Exception as exc:
        logger.debug("[PluginHost] 独立编译预热不可用: {}", exc)


def _analyzer(pipe):
    # 只有宿主编译器和内核参与此连接。插件源码作为字节传入，绝不导入目标插件。
    handlers = _compiler_handlers()
    with pipe:
        try:
            pipe.send_bytes(b"ready")
            while pipe.poll(15):
                name, args = marshal.loads(pipe.recv_bytes(5 * 1024 * 1024))
                pipe.send_bytes(handlers[name](*args) or b"")
        except EOFError, OSError:
            # Windows 上宿主关闭管道后，poll 本身也可能报告 BrokenPipeError。
            return


def _isolated(size, fn, *args, packed=False):
    """大文件的 AST 和编译共用同一个编译器，只接收当前编译器现场生成的结果。"""
    if (
        # 入口还要遍历语法树。中等大小的密集定义也会长时间占用主解释器。
        size < (16 * 1024 if fn is _entry_data else _ISOLATED_CHILD_BYTES)
        or (
            getattr(sys, "frozen", False)
            and fn.__name__ not in {"_analyze_in_worker", "_imports_in_worker", "_entry_data", "_compile_bytes"}
        )
        or getattr(_compiler, "disabled", False)
        or threading.current_thread() is threading.main_thread()
    ):
        return None
    try:
        use_process = _use_process()
        instance = getattr(_compiler, "instance", None)
        if use_process and instance is not None and not isinstance(instance, _FrozenCompiler):
            # 监听线程可能在本模块热更新前已创建子解释器，在原线程先回收旧实例。
            close_compiler()
        if getattr(_compiler, "instance", None) is None:
            if use_process:
                _compiler.instance = _FrozenCompiler()
            else:
                from concurrent import interpreters

                _compiler.instance = interpreters.create()
        _compiler.expires = time.monotonic() + _MAX_AGE
        payload = _compiler.instance.call(fn, *args)
        if payload is not None:
            return payload if packed else marshal.loads(payload)
    except Exception as exc:
        close_compiler()
        if not getattr(sys, "frozen", False):
            _compiler.disabled = True
        logger.debug("[PluginHost] 独立编译不可用，回到监听线程: {}", exc)
    return None


def _compile_child(raw: bytes, filename: str, *, packed: bool = False) -> CodeType | bytes:
    code = _isolated(len(raw), _compile_bytes, raw, filename, sys.flags.optimize, packed=packed)
    if code is not None:
        return code
    return compile(raw, filename, "exec", dont_inherit=True)


def _entry_data(source, filename, ui, optimize, guard_path, *options):
    """两个解释器共用同一分析与编译路径，只返回语法事实，授权由宿主当场判定。"""
    import ast

    # 带默认参数的函数会让 Interpreter.call 回退到按模块导入，连带加载宿主和日志库。
    split_path = options[0] if options else None

    if guard_path and guard_path != ":bundled:":
        # 导入 app 会启动 Qt 线程守卫。只从已加载的宿主模块路径载入 AST 检查器。
        import importlib.util
        import sys

        key = "_drifox_preflight_analysis"
        guard = sys.modules.get(key)
        if guard is None:
            spec = importlib.util.spec_from_file_location(key, guard_path)
            if spec is None or spec.loader is None:
                raise ImportError("无法定位宿主 AST 检查器")
            guard = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(guard)
            sys.modules[key] = guard
    else:
        from drifox_zero.loaders import _ast_guard as guard

    tree = None
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        entry = code = None
        analysis = guard._SourceAnalysis([], False, [], True)
    else:
        # Interpreter.call 不接受带闭包变量的函数，遍历不能捕获局部 ast。
        entry = False
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "register":
                entry = True
                break
        analysis = guard.analyze_tree(tree, {"register_ui" if ui else "register"}, source)
        # UI 使用源码自身的 future 设置，工具与 _code_cache 保持一致。
        code = None
        if analysis.has_register:
            try:
                code = compile(tree, filename, "exec", dont_inherit=ui, optimize=optimize)
            except SyntaxError:
                # 顶层 return 等错误只能在编译时发现，留给加载器报告，后续保存仍可预编译。
                pass
    if code is not None and tree is not None and split_path and "__drifox_demand__" not in source:
        try:
            if split_path == ":bundled:":
                from . import _tool_split as splitter
            else:
                import importlib.util
                import sys

                key = "_drifox_tool_split"
                splitter = sys.modules.get(key)
                if splitter is None:
                    spec = importlib.util.spec_from_file_location(key, split_path)
                    if spec is None or spec.loader is None:
                        raise ImportError("工具声明分析器不可用")
                    splitter = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(splitter)
                    sys.modules[key] = splitter
            code = splitter.split(tree, code)
        except Exception:
            # 静态拆分可选，原始源码已完整编译。不能丢掉声明或跳过授权。
            pass
    if guard_path:
        import marshal

        return marshal.dumps((entry, analysis.to_json(), code))
    return entry, analysis, code


class _Prepared(NamedTuple):
    version: tuple[int, ...]
    source: str
    entry: bool | None
    analysis: _ast_guard._SourceAnalysis
    code: CodeType | tuple[CodeType, dict[str, bytes]] | None
    expires: float
    batch: threading.Event | None = None


class _PanelCode(NamedTuple):
    source_size: int
    payload: bytes


class _PreparedChild(NamedTuple):
    source: bytes
    code: CodeType | bytes | SyntaxError | _PanelCode
    expires: float
    batch: threading.Event | None = None


_pending: dict[Path, _Prepared | _PreparedChild] = {}
# 启动编译器的短期结果不占用热更新队列，按路径一次性取出。
_panels: dict[Path, tuple[float, _PanelCode]] = {}
_lock = threading.Lock()


@contextmanager
def startup_compiler(batch: threading.Event):
    """标记本次首窗预编译。批次结束后不再接收迟到的结果。"""
    _compiler.batch = batch
    try:
        yield
    finally:
        _compiler.batch = None
        close_compiler()


def finish_startup(batch: threading.Event) -> None:
    """释放启动队列，仅短暂保留已在后台压缩的子模块，不保留插件或窗口。"""
    batch.set()
    now = time.monotonic()
    with _lock:
        candidates = []
        for path, item in tuple(_pending.items()):
            if item.batch is batch:
                del _pending[path]
                if isinstance(item.code, _PanelCode) and item.expires >= now:
                    candidates.append((path, item.code))
        if candidates:
            _panels.clear()
            remaining = _MAX_PANEL_BYTES
            for path, code in sorted(candidates, key=lambda pair: len(pair[1].payload)):
                remaining -= len(code.payload)
                if remaining < 0:
                    break
                _panels[path] = (now + _PANEL_AGE, code)


@contextmanager
def batch_window():
    """只为队首目标借用空余字节预算。普通监听及其它编译线程仍按原限额工作。"""
    previous = getattr(_compiler, "limit", _MAX_FILES)
    _compiler.limit = _MAX_BATCH_FILES
    try:
        yield
    finally:
        _compiler.limit = previous


def version_of(stamp) -> tuple[int, ...]:
    return stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns


def expire_pending() -> None:
    """被去重、停用或未进入加载器的候选项，静默期也能回收。"""
    if getattr(_compiler, "instance", None) is not None and time.monotonic() >= _compiler.expires:
        close_compiler()
    with _lock:
        if _pending or _panels:
            now = time.monotonic()
            for path, item in tuple(_pending.items()):
                if item.expires < now:
                    del _pending[path]
            for path, (expires, _) in tuple(_panels.items()):
                if expires < now:
                    del _panels[path]


def decode_entry(raw: bytes) -> str:
    """与原入口读取的 UTF-8 和通用换行语义一致。"""
    return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _event_limit():
    return max(_MAX_EVENTS, getattr(_compiler, "limit", _MAX_FILES))


def prepare_runtime(root: Path, components, group) -> None:
    """只准备当前目录下实际由运行时加载器扫描的一级入口，跨组件共享限额。"""
    from .runtime_component_loader import _LOADER_SPECS

    targets = components.intersection(_LOADER_SPECS)
    if "providers" in components:
        targets.add("providers")
    if not targets or sum(len(group[key]) for key in targets) > _event_limit():
        return
    limit = getattr(_compiler, "limit", _MAX_FILES)
    seen = set()
    for component in sorted(targets):
        directory = root / component
        if directory.is_symlink():
            continue
        for kind, filename in group[component]:
            path = Path(filename)
            if kind == 3 or path.parent != directory or path.suffix != ".py" or path.name.startswith("_"):
                continue
            if path in seen:
                continue
            seen.add(path)
            try:
                _prepare(path)
            except Exception as exc:
                logger.debug("[PluginHost] 运行时入口预编译失败，加载时重新检查 {}: {}", path, exc)
            if len(seen) >= limit:
                return


def _prepare(path: Path, *, ui: bool = False) -> str | None:
    stamp = path.lstat()
    # 只有专用批处理线程接收超大入口，保持普通监听的小文件限额。
    limit = _MAX_BATCH_BYTES if getattr(_compiler, "limit", _MAX_FILES) > _MAX_FILES else _MAX_BYTES
    minimum = 1 if getattr(_compiler, "startup", False) else _MIN_ENTRY_BYTES
    if not stat.S_ISREG(stamp.st_mode) or not minimum <= stamp.st_size <= limit:
        return
    raw = read_source(path, limit + 1)
    if len(raw) > limit or version_of(stamp) != version_of(path.stat()):
        return
    source = decode_entry(raw)
    filename = str(path)
    # 打包版由编译进程从归档导入检查器，__file__ 不保证存在于实际文件系统。
    guard_path = ":bundled:" if getattr(sys, "frozen", False) else _ast_guard.__file__
    split_path = None
    if not ui and path.parent.name == "tools":
        split_path = ":bundled:" if getattr(sys, "frozen", False) else str(Path(__file__).with_name("_tool_split.py"))
    size = max(stamp.st_size, 16384) if getattr(_compiler, "startup", False) else stamp.st_size
    prepared = _isolated(size, _entry_data, source, filename, ui, sys.flags.optimize, guard_path, split_path)
    if prepared is not None:
        entry, facts, code = prepared
        analysis = _ast_guard._SourceAnalysis.from_json(facts)
        if analysis is not None:
            _remember(path, _Prepared(version_of(stamp), source, entry, analysis, code, time.monotonic() + _MAX_AGE))
            return source
    local = _entry_data(source, filename, ui, sys.flags.optimize, None, ":bundled:" if split_path else None)
    assert isinstance(local, tuple)
    entry, analysis, code = local
    _remember(path, _Prepared(version_of(stamp), source, entry, analysis, code, time.monotonic() + _MAX_AGE))

    return source


def _source_bytes(item: _Prepared | _PreparedChild) -> int:
    return item.version[2] if isinstance(item, _Prepared) else len(item.source)


def _remember(path: Path, item: _Prepared | _PreparedChild) -> None:
    limit = getattr(_compiler, "limit", _MAX_FILES)
    batch = getattr(_compiler, "batch", None)
    with _lock:
        if batch is not None:
            current = _pending.get(path)
            if batch.is_set() or (current is not None and current.batch is not batch):
                return
            item = item._replace(batch=batch)
        _panels.pop(path, None)
        _pending.pop(path, None)
        # 仅扩展同批小入口的数量，所有线程共享原有 2 MiB 源码上限。
        used = sum(map(_source_bytes, _pending.values())) + _source_bytes(item)
        # 预测的 UI 模块不得挤掉即将使用的工具或监听线程的热更新结果。
        if batch is not None and (len(_pending) >= limit or used > _MAX_PENDING_BYTES):
            return
        while len(_pending) >= limit or used > _MAX_PENDING_BYTES:
            used -= _source_bytes(_pending.pop(next(iter(_pending))))
        _pending[path] = item


def _prepare_child(path: Path, root: Path, *, packed: bool = False) -> None:
    """子模块按 SourceFileLoader 的原始字节编译，既不导入，也不把它当作入口授权。"""
    stamp = path.lstat()
    if not stat.S_ISREG(stamp.st_mode) or stamp.st_size > _MAX_BYTES:
        return
    if not path.resolve().is_relative_to(root.resolve()):
        return
    raw = read_source(path, _MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES or version_of(stamp) != version_of(path.stat()):
        return
    try:
        code = _compile_child(raw, str(path), packed=packed)
        if isinstance(code, bytes) and getattr(_compiler, "batch", None) is not None:
            # 只在启动线程压缩。随包保存源码长度，防止前缀相同的短文件误用旧结果。
            code = _PanelCode(len(raw), zlib.compress(raw + code, 1))
    except SyntaxError as exc:
        # 保留原异常类型、源码行和定位信息，不持有监听线程的异常栈。
        code = type(exc)(*exc.args)
    _remember(path, _PreparedChild(raw, code, time.monotonic() + _MAX_AGE))


def check_child_syntax(path: Path) -> None:
    """候选明确有语法错误时复核原文，避免先销毁旧窗口再重新注册。"""
    with _lock:
        item = _pending.get(path)
    if isinstance(item, _PreparedChild) and isinstance(item.code, SyntaxError) and item.expires >= time.monotonic():
        try:
            current = read_source(path, len(item.source) + 1, confined=True)
        except FileNotFoundError:
            # 后续保存可能已经移除这个文件及其导入。以入口实际加载为准。
            return
        if current == item.source:
            raise type(item.code)(*item.code.args)


def take_child_code(path: Path, source: bytes) -> CodeType | None:
    """加载器复读源码，避免同尺寸快速改写或恢复时间戳时执行旧代码。"""
    with _lock:
        item = _pending.get(path)
        panel = _panels.pop(path, None)
        if isinstance(item, _PreparedChild):
            del _pending[path]
        elif item is not None or panel is None:
            return None
    if isinstance(item, _PreparedChild):
        if item.expires < time.monotonic() or item.source != source:
            return None
        if isinstance(item.code, SyntaxError):
            raise item.code
        if isinstance(item.code, CodeType):
            return item.code
        saved = item.code
    else:
        if panel is None or panel[0] < time.monotonic():
            return None
        saved = panel[1]
    # 仅接受本进程启动的编译器产物。不读磁盘字节码，锁外逐字节核对源码后再反序列化。
    try:
        if isinstance(saved, _PanelCode):
            if saved.source_size != len(source):
                return None
            raw = zlib.decompress(saved.payload)
            if not raw.startswith(source):
                return None
            code = marshal.loads(memoryview(raw)[saved.source_size :])
        else:
            code = marshal.loads(saved)
    except EOFError, TypeError, ValueError, zlib.error:
        return None
    return code if isinstance(code, CodeType) else None


def prepare_changes(events, *, ui: bool = False, ui_root: Path | None = None, packed_children: bool = False) -> None:
    """批量安装、删除和不属于当前 UI 目录的辅助文件走常规加载。"""
    if len(events) > _event_limit():
        return
    limit = getattr(_compiler, "limit", _MAX_FILES)
    seen = set()
    for kind, filename in events:
        path = Path(filename)
        if kind == 3 or path in seen or path.suffix != ".py":
            continue
        child = False
        if ui:
            if ui_root is not None:
                if not path.is_relative_to(ui_root) or ".." in path.parts:
                    continue
                child = path != ui_root / "__init__.py"
            elif path.name != "__init__.py" or not (path.parent.name == "ui" or (path.parent.name == "pyqt5" and path.parent.parent.name == "ui")):
                continue
        elif path.parent.name == "tools" and path.name.startswith("_") and not path.name.startswith("__"):
            child = True
        elif (
            path.parent.name != "tools"
            or path.name.startswith(("_", "test_"))
            or path.name.endswith("_test.py")
            or path.name == "conftest.py"
        ):
            continue
        seen.add(path)
        try:
            if child:
                _prepare_child(path, ui_root if ui and ui_root is not None else path.parent, packed=packed_children)
            else:
                _prepare(path, ui=ui)
        except Exception as exc:
            logger.debug("[PluginHost] 预编译失败，加载时重新检查 {}: {}", path, exc)
        if len(seen) >= limit:
            break


def peek(path: Path, version: tuple[int, ...]) -> _Prepared | None:
    """发现阶段只查入口是否存在，版本戳不参与放行和字节码选择。"""
    with _lock:
        item = _pending.get(path)
        if isinstance(item, _Prepared) and item.version == version and item.expires >= time.monotonic():
            return item
        return None


def take_tool_code(path: Path, source: str):
    """仅工具加载器接收分离的实现。普通入口仍遵守 take_code 的返回类型。"""
    with _lock:
        item = _pending.get(path)
        if isinstance(item, _Prepared) and isinstance(item.code, tuple):
            _pending.pop(path)
        else:
            item = None
    if item is None:
        return take_code(path, source)
    if item.expires < time.monotonic() or item.source != source:
        return None
    _ast_guard.remember_analysis(source, ("register",), item.analysis)
    return item.code


def take_code(path: Path, source: str) -> CodeType | None:
    """只交付一次。路径和源码须完全一致，最终放行仍由统一 AST 网关决定。"""
    with _lock:
        item = _pending.pop(path, None)
    if not isinstance(item, _Prepared) or item.expires < time.monotonic() or item.source != source:
        return None
    if path.parent.name == "ui" or (path.parent.name == "pyqt5" and path.parent.parent.name == "ui"):
        _ast_guard.remember_analysis(source, ("register_ui",), item.analysis, live=True)
    else:
        _ast_guard.remember_analysis(source, ("register",), item.analysis)
    if isinstance(item.code, tuple):
        return compile(source, str(path), "exec")
    return item.code


def prepare_ui_startup(directories) -> None:
    """启动线程优先准备 UI 入口，再用剩余预算编译同级大模块，不执行插件代码。"""
    remaining = _MAX_PENDING_BYTES
    slots = _MAX_BATCH_FILES
    folders = []
    batch = getattr(_compiler, "batch", None)
    with batch_window():
        for directory in directories:
            if batch is not None and batch.is_set():
                return
            try:
                from ..dependencies import frontend_compat
                folder = frontend_compat.pyqt5_directory(directory)
                entry = folder / "__init__.py"
                if folder.is_symlink() or folder.is_junction() or not entry.is_file() or entry.is_symlink():
                    continue
                folders.append(folder)
                size = entry.lstat().st_size
                if _MIN_ENTRY_BYTES <= size <= min(remaining, _MAX_BYTES):
                    prepare_changes([(1, str(entry))], ui=True, ui_root=folder)
                    remaining -= size
                    slots -= 1
                    if not slots:
                        return
            except OSError:
                continue

        # 只选达到独立编译门槛的普通源文件，避免大量小文件与 Qt 争用解释器。
        for folder in folders:
            if remaining < _ISOLATED_CHILD_BYTES:
                return
            try:
                for path in folder.iterdir():
                    if batch is not None and batch.is_set():
                        return
                    if path.suffix != ".py" or path.name == "__init__.py" or not path.stem.isidentifier():
                        continue
                    stamp = path.lstat()
                    if not stat.S_ISREG(stamp.st_mode):
                        continue
                    if _ISOLATED_CHILD_BYTES <= stamp.st_size <= min(remaining, _MAX_BYTES):
                        # 启动时预猜的面板多数不会立即打开，保留编译器原始返回值直到实际导入。
                        prepare_changes([(1, str(path))], ui=True, ui_root=folder, packed_children=True)
                        remaining -= stamp.st_size
                        slots -= 1
                        if not slots or remaining < _ISOLATED_CHILD_BYTES:
                            return
            except OSError:
                continue


def prepare_startup(directories, ready: threading.Event | None = None, *, runtime=()):
    """先处理工具，再按剩余预算准备执行端的运行时入口。不导入插件，不等待使用方。"""
    try:
        _compiler.startup = True
        with batch_window():
            remaining = _MAX_PENDING_BYTES
            count = 0
            batch = getattr(_compiler, "batch", None)
            for directory in directories:
                if batch is not None and batch.is_set():
                    return
                folder = directory / "tools"
                if folder.is_symlink() or not folder.is_dir():
                    continue
                try:
                    helper_sources = []
                    helpers = []
                    for path in folder.iterdir():
                        if path.suffix == ".py" and path.name.startswith("_") and not path.name.startswith("__"):
                            if len(helpers) < _MAX_BATCH_FILES:
                                helpers.append(path)
                            continue
                        if (
                            path.suffix != ".py"
                            or path.name.startswith(("_", "test_"))
                            or path.name.endswith("_test.py")
                        ):
                            continue
                        count += 1
                        if count > _MAX_BATCH_FILES:
                            return
                        size = path.lstat().st_size
                        if size > min(remaining, _MAX_BATCH_BYTES):
                            continue
                        remaining -= size
                        try:
                            source = _prepare(path)
                            if source and "source_to_code" in source:
                                helper_sources.append(source)
                        except Exception as exc:
                            logger.debug("[PluginHost] 保留工具原始加载路径 {}: {}", path, exc)
                    # 名称只用于猜测预编译目标，绝不据此执行或放行。加载器仍须复读本代完整字节。
                    for child in helpers:
                        if not any(child.stem[1:] in src for src in helper_sources):
                            continue
                        size = child.lstat().st_size
                        if count >= _MAX_BATCH_FILES or size > min(remaining, _MAX_BYTES):
                            continue
                        remaining -= size
                        count += 1
                        try:
                            _prepare_child(child, folder)
                        except Exception as exc:
                            logger.debug("[PluginHost] 保留工具子模块原始编译路径 {}: {}", child, exc)
                except OSError:
                    continue
            if runtime:
                from .runtime_component_loader import _entry_paths

                for directory in runtime:
                    try:
                        for path in _entry_paths(directory):
                            if count >= _MAX_BATCH_FILES or (batch is not None and batch.is_set()):
                                return
                            size = path.lstat().st_size
                            if size < _MIN_ENTRY_BYTES or size > min(_MAX_BATCH_BYTES, remaining):
                                continue
                            count += 1
                            remaining -= size
                            _prepare(path)
                    except Exception:
                        logger.debug("跳过运行时入口预编译 {}", directory, exc_info=True)
    finally:
        _compiler.startup = False
        # 结果已经可用。编译进程退出和回收句柄仍由本线程负责，首窗无须等它退出。
        if ready is not None:
            ready.set()
        close_compiler()


def split_tool(parsed, code):
    """同步加载优先使用守卫的 AST。大入口命中磁盘缓存后不在 UI 线程重新解析。"""
    import ast

    from ._tool_split import split

    try:
        if isinstance(parsed, str):
            if len(parsed) >= 4096 and threading.current_thread() is threading.main_thread():
                return code
            parsed = ast.parse(parsed)
        return split(parsed, code)
    except Exception as exc:
        logger.debug("[PluginHost] 保留原工具定义 {}: {}", code.co_filename, exc)
        return code
