"""在独立解释器验证启动冻结和插件卸载，不改变 pytest 的全局 GC 状态。"""

import gc
import os
import subprocess
import sys
import weakref
from pathlib import Path
from types import ModuleType


def _probe():
    from plugins.qt_frontend.loaders import webview_imports as imports
    from plugins.qt_frontend.utils import memory_governor as governor

    def load(name):
        module = ModuleType("ui_plugin_" + name)
        sys.modules[module.__name__] = module
        # 用真实的包索引和卸载流程，只省略与回收无关的服务注入。
        policy = imports.WebViewImports(Path.cwd())
        policy.root_name = module.__name__
        policy.owner = name
        policy.members[module.__name__] = module
        imports._packages[name] = policy
        module.__dict__[imports._POLICY] = policy
        module.__dict__["data"] = bytearray(8 * 1024 * 1024)
        module.__dict__["callback"] = lambda: module.__dict__["data"]
        return weakref.ref(module)

    old = load("startup")
    assert governor.freeze_startup_objects() > 0
    late = load("later")
    imports.retire_ui_package("later")
    gc.collect()
    assert late() is None and old() is not None
    assert gc.get_freeze_count() > 0
    imports.retire_ui_package("startup")
    assert gc.get_freeze_count() == 0
    gc.collect()
    assert old() is None

    # 不干预其它宿主主动建立的永久代。
    gc.freeze()
    assert governor.freeze_startup_objects() == 0
    load("external")
    imports.retire_ui_package("external")
    assert gc.get_freeze_count() > 0
    gc.unfreeze()


def test_startup_package_can_be_collected_after_unload(tmp_path):
    subprocess.run(
        [sys.executable, "-m", "tests._desktop_isolation", str(Path(__file__).resolve())],
        cwd=Path(__file__).resolve().parents[2],
        env=dict(os.environ, DRIFOX_DATA_DIR=str(tmp_path)),
        timeout=30,
        check=True,
    )


if __name__ == "__main__":
    _probe()
