# -*- coding: utf-8 -*-
"""服务组件单独装载插件根的任务策略，同代的所有会话共用一份定义。"""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


def load_manager_module():
    path = Path(__file__).resolve().parents[1] / "manager.py"
    spec = spec_from_file_location(f"{__package__}.manager", path)
    if spec is None or spec.loader is None:
        raise ImportError(str(path))
    module = module_from_spec(spec)
    exec(compile(path.read_bytes(), str(path), "exec", dont_inherit=True), vars(module))
    return module
