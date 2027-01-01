# -*- coding: utf-8 -*-
"""
DriFox 桌面分发入口
"""

import os
import sys
import warnings


def _configure_macos_allocator() -> None:
    # libmalloc 早于 Python 初始化。应用包由 Launch Services 注入，源码直启只在
    # 首次进入时替换当前进程，保留 PID、解释器选项和参数，不重跑调试器或外部启动器。
    if os.environ.pop("DRIFOX_BUNDLE_MALLOC_DEFAULT", None) == "1":
        if os.environ.get("MallocSpaceEfficient") == "1":
            del os.environ["MallocSpaceEfficient"]
        if os.environ.pop("DRIFOX_PYTHON_MALLOC_DEFAULT", None) == "1" and os.environ.get("PYTHONMALLOC") == "malloc":
            del os.environ["PYTHONMALLOC"]
        return
    if (
        "MallocSpaceEfficient" in os.environ
        or getattr(sys, "frozen", False)
        or hasattr(sys, "_MEIPASS")
        or sys.argv[1:2] == ["--drifox-startup-animation"]
        or sys.gettrace() is not None
        or not sys.argv
        or sys.orig_argv[-len(sys.argv) :] != sys.argv
        or os.path.abspath(sys.argv[0]) != os.path.abspath(__file__)
    ):
        return
    # runpy 可能将 sys.argv 临时换成应用参数，原命令中脚本前只允许解释器选项。
    options = iter(sys.orig_argv[1 : -len(sys.argv)])
    for option in options:
        if option in ("-X", "-W", "--check-hash-based-pycs"):
            next(options, None)
        elif not option.startswith("-") or option.startswith(("-c", "-m")):
            return
    env = {**os.environ, "MallocSpaceEfficient": "1", "DRIFOX_BUNDLE_MALLOC_DEFAULT": "1"}
    # 常规 CPython 的小对象也交由系统分配，避免两套分配器各自保留空闲页。
    # 自由线程构建依赖 mimalloc，调试构建和开发模式保留解释器自己的检查。
    if (
        sys.implementation.name == "cpython"
        and "t" not in getattr(sys, "abiflags", "")
        and not hasattr(sys, "gettotalrefcount")
        and not sys.flags.dev_mode
        and not sys.flags.ignore_environment
        and "PYTHONMALLOC" not in env
    ):
        env.update(PYTHONMALLOC="malloc", DRIFOX_PYTHON_MALLOC_DEFAULT="1")
    try:
        os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], env)
    except OSError as exc:
        # 分配器策略是可选优化，解释器不可重新执行时仍可正常启动。
        warnings.warn(f"无法启用 macOS 内存节约模式：{exc}", RuntimeWarning)


if __name__ == "__main__" and sys.platform == "darwin":
    _configure_macos_allocator()

# Loguru 创建默认 stderr 输出时即读取此设置。异常栈局部变量可能含模型凭据。
os.environ["LOGURU_DIAGNOSE"] = "NO"


def _worker_cpus(allowed):
    # 不扩展容器或启动器的 CPU 集合。小核数机器仅调整优先级。
    if len(allowed) < 4:
        return None
    reserve = 2 if len(allowed) >= 12 else 1
    return sorted(allowed)[:-reserve]


def _schedule_backend() -> None:
    """只调整桌面执行进程。在创建线程和工具子进程前设置，保留用户已有的较低优先级。"""
    if os.environ.get("DRIFOX_BACKEND_SCHEDULING") == "0":
        return
    if sys.platform == "win32":
        import psutil

        try:
            worker = psutil.Process()
            if worker.nice() == psutil.NORMAL_PRIORITY_CLASS:
                worker.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        except (psutil.Error, OSError):
            pass
        # 单个掩码无法代表跨处理器组的集合。拓扑未知时也仅调整优先级。
        if 0 < (os.cpu_count() or 0) <= 64:
            try:
                worker = psutil.Process()
                if cpus := _worker_cpus(worker.cpu_affinity()):
                    worker.cpu_affinity(cpus)
            except (psutil.Error, OSError, ValueError, AttributeError):
                pass
    elif sys.platform in ("darwin", "linux"):
        try:
            if os.getpriority(os.PRIO_PROCESS, 0) < 5:
                os.setpriority(os.PRIO_PROCESS, 0, 5)
        except (AttributeError, OSError):
            pass
    if sys.platform == "linux":
        try:
            if cpus := _worker_cpus(os.sched_getaffinity(0)):
                os.sched_setaffinity(0, cpus)
        except (AttributeError, OSError):
            pass


def main():
    from pathlib import Path
    from drifox_zero import configure

    if "--backend-worker" in sys.argv[1:]:
        import socket

        with socket.socket(fileno=int(os.environ.pop("ZERO_PROCESS_FD"))) as channel:
            channel.set_inheritable(False)
            _schedule_backend()
            configure(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent, mode="cli")
            from drifox_zero.application import launch

            return launch("backend", channel)

    # 分发根选定后不可切换。预览使用自己的配置、历史、插件与单实例锁。
    preview = "--zero-preview" in sys.argv[1:]
    mode = "zero-desktop" if preview or "--zero-desktop" in sys.argv[1:] else "desktop"
    if preview:
        os.environ["DRIFOX_DATA_DIR"] = str(Path.home() / ".drifox-zero-preview")
    configure(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent, mode=mode)
    from drifox_zero.application import launch

    return launch(mode, preview=preview) if mode == "zero-desktop" else launch(mode)


if __name__ == "__main__":
    # PyInstaller 打包后 sys.executable 是 app 二进制本身，multiprocessing 拉起
    # 的辅助子进程（resource_tracker / spawn worker）不再由 python 解释器执行 ——
    # bootloader 不认 `-c`，会把它当「正常启动」重跑整个应用。而 loguru 每个
    # enqueue=True sink 都会创建 SimpleQueue/Event/Lock，首次调用即拉起
    # resource_tracker → 子进程重跑 app → 它又建 sink 又拉 tracker → 无限自激。
    # 实测（2026-10-28 打包版）：每 1-2s 派生一个主实例，17 分钟累计 221 个 PID。
    #
    # PyInstaller 的 pyi_rth_multiprocessing 已把本函数换成分流实现：命中
    # `-c "from multiprocessing.resource_tracker import main"` 时只 exec 那段代码
    # 然后 sys.exit()，不再进入 main()。源码运行时它是 no-op（先判 sys.frozen）。
    # 位置必须在 __main__ 块内、main() 之前：rthook 在解释器启动时已完成替换。
    import multiprocessing

    multiprocessing.freeze_support()
    main()
