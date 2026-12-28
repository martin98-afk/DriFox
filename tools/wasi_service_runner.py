"""复制为宿主私有 WASI 运行时的 runner.py。只在该运行时的独立解释器中执行。"""

import os
import sys
import threading
from pathlib import Path


def _watch_host(option):
    if not option.startswith("--lifeline="):
        raise ValueError("缺少宿主进程管道")
    fd = int(option.removeprefix("--lifeline="))
    if os.name == "nt":
        import msvcrt

        fd = msvcrt.open_osfhandle(fd, os.O_RDONLY | os.O_BINARY)
    os.set_inheritable(fd, False)
    if os.read(fd, 1) != b"1":
        raise RuntimeError("宿主已退出")

    def wait_for_exit():
        # 独立于业务 stdin。即使客户机正在死循环，也能收到宿主写端关闭。
        try:
            os.read(fd, 1)
        finally:
            os._exit(1)

    threading.Thread(target=wait_for_exit, name="wasi-host-watch", daemon=True).start()


def main():
    from importlib import import_module

    _watch_host(sys.argv[1])
    wasmtime = import_module("wasmtime")

    runtime = Path(__file__).resolve().parent / "guest"
    snapshot = Path(sys.argv[2]).resolve(strict=True)
    config = wasmtime.Config()
    config.wasm_threads = False
    config.cranelift_opt_level = "none"
    engine = wasmtime.Engine(config)
    # 模块、标准库及启动脚本均来自宿主。插件只提供只读快照中的 Python 源码与数据。
    module = wasmtime.Module.from_file(engine, str(runtime / "python.wasm"))
    wasi = wasmtime.WasiConfig()
    wasi.argv = [
        "/usr/local/bin/python3.14",
        "-I",
        "-B",
        "-S",
        "-u",
        "-c",
        "import sys; sys.path.insert(0, '.'); from _engine._service_worker import serve_wasi; serve_wasi()",
    ]
    wasi.preopen_dir(str(runtime / "lib"), "/usr/local/lib", fs_mutable=False)
    wasi.preopen_dir(str(snapshot), ".", fs_mutable=False)
    wasi.inherit_stdin()
    wasi.inherit_stdout()
    store = wasmtime.Store(engine)
    store.set_limits(memory_size=128 * 1024 * 1024, memories=1, instances=1)
    store.set_wasi(wasi)
    linker = wasmtime.Linker(engine)
    linker.define_wasi()
    instance = linker.instantiate(store, module)
    instance.exports(store)["_start"](store)


if __name__ == "__main__":
    main()
