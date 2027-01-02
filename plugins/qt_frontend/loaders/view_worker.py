"""只在 spawn 子进程中加载业务模块，不执行 UI 包的注册入口。"""

import importlib.util
import os
import sys
from pathlib import Path

from drifox_zero.loaders._service_worker import encode, serve_actions


def serve(channel, directory, config):
    names, data_dir = config
    os.environ["DRIFOX_DATA_DIR"] = data_dir
    os.chdir(directory)
    sys.dont_write_bytecode = True
    ui = Path(directory) / "ui"
    if (ui / "pyqt5").is_dir():
        ui = ui / "pyqt5"
    try:
        spec = importlib.util.spec_from_file_location(
            "_drifox_view_worker", ui / "worker.py", submodule_search_locations=[str(ui)]
        )
        if spec is None or spec.loader is None:
            raise ImportError("业务入口不可用")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        actions = {name: vars(module)[name] for name in names}
        if not all(map(callable, actions.values())):
            raise TypeError("业务动作不可调用")
    except BaseException as exc:
        channel.sendall(encode([False, type(exc).__name__]))
        return
    serve_actions(channel, module, actions)
