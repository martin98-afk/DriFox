"""真实 UI 注册表与输入按钮，包含对未修改的 12 个普通 Python 子模块的重复导入。"""

from statistics import median, quantiles
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
def test_ui_module_reload(qapp, tmp_path):
    registry = UIPluginRegistry()
    name = "reload-ui-benchmark"
    ui = tmp_path / "ui"
    ui.mkdir()
    entry = ui / "__init__.py"
    imports = []
    for index in range(12):
        imports.append(f"from . import part{index}")
        implementation = "".join(f"def label{i}(v): return str(v + {i})\n" for i in range(50))
        write_text_keep_eol(ui / f"part{index}.py", implementation)
    source = "\n".join(imports) + (
        "\ndef register_ui(registry):\n"
        "    registry.register_input_button('reload-ui-benchmark', 'reload-item', tooltip=part0.label0(VERSION))\n"
    )
    write_text_keep_eol(entry, source + "VERSION = 0\n")
    times, stalls = [], []
    try:
        assert registry.load_plugin(name, tmp_path)
        for version in range(1, 26):
            write_text_keep_eol(entry, source + f"VERSION = {version}\n")
            loop = QEventLoop()
            QTimer.singleShot(0, loop.quit)
            start = perf_counter()
            assert registry.reload_plugin(name, tmp_path)
            times.append((perf_counter() - start) * 1000)
            loop.exec_()
            stalls.append((perf_counter() - start) * 1000)
            assert [b.tooltip for b in registry.get_input_buttons()] == [str(version)]
    finally:
        registry.unload_plugin(name)
    assert not registry.get_input_buttons()
    p95 = quantiles(times, n=100, method="inclusive")[94]
    print(f"ui p50_ms={median(times):.2f} p95_ms={p95:.2f} qt_max_delay_ms={max(stalls):.2f}")
