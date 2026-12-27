"""离线测量文件批次归属、真实目标重扫和模块清理。用临时目录，不加载用户插件。"""

from __future__ import annotations

import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType

from loguru import logger
from PyQt5.QtCore import QObject

from plugins.extension_host.host import PluginHostService
from drifox_zero import kernel
from plugins.extension_host.managers.plugin_manager import PluginManager
from tools.eol_guard import write_text_keep_eol


def measure(label, fn, rounds=21):
    fn()
    elapsed = []
    for _ in range(rounds):
        start = time.perf_counter_ns()
        fn()
        elapsed.append((time.perf_counter_ns() - start) / 1e6)
    print(f"{label} median={statistics.median(elapsed):.3f}ms p95={sorted(elapsed)[int(rounds * 0.95)]:.3f}ms")


def main():
    logger.remove()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        pm = PluginManager()
        pm._initialized = True
        pm._SYSTEM_PLUGIN_DIR = base
        pm._safe_mode = True
        pm._get_disabled_set = set
        pm._allow_user_override = lambda: False
        pm._invalidate_discovery_cache = lambda: None
        PluginManager._instance = pm
        host = PluginHostService.__new__(PluginHostService)
        QObject.__init__(host)
        emitted = []
        host._hot_reload_requested.connect(lambda name, comp: emitted.append((name, comp)))
        changes = []
        for i in range(40):
            name = f"demo-{i:02}"
            root = base / name
            manifest = root / ".drifox-plugin" / "plugin.json"
            manifest.parent.mkdir(parents=True)
            write_text_keep_eol(manifest, json.dumps({"name": name, "version": "1.0.0"}))
            for component in ("commands", "skills"):
                (root / component).mkdir()
                for n in range(8):
                    path = root / component / f"{n}.md"
                    write_text_keep_eol(path, "example")
                    changes.append((2, str(path)))
            pm._plugins[name] = pm._scan_one_plugin_dir(root, "system", activate=False)
        prefixes = host._build_plugin_path_index()

        def dispatch():
            emitted.clear()
            host._emit_precise_known_changes(changes, prefixes)
            assert len(emitted) == 80

        measure("classify 640 files / 40 plugins", dispatch)
        kernel._registry = kernel.ComponentReloaderRegistry()
        services = []
        for component in ("commands", "skills"):
            kernel._registry.register(component, lambda ctx: services.append(ctx.component) or True)
        host.emit_plugin_changed = lambda *args: None

        def reload_pair():
            services.clear()
            host._pending_reload_targets = {("demo-00", "commands"), ("demo-00", "skills")}
            host._do_debounced_reload()
            assert services == ["commands", "skills"]

        measure("rescan + dispatch 2 components (stub handlers)", reload_pair)

        def purge():
            mod = ModuleType("demo_owned_module")
            mod.__file__ = str(base / "demo-00" / "owned.py")
            sys.modules[mod.__name__] = mod
            assert host._purge_module_prefixes([mod.__name__], base / "demo-00") == [mod.__name__]

        measure("purge 1 module", purge)


if __name__ == "__main__":
    main()
