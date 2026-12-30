"""离屏启动时加载一批已有 ID 的钩子。只注册，不触发执行。"""

import json
from statistics import median
from time import perf_counter

import pytest
from loguru import logger

from plugins.conversation_engine.core.hooks.hook_manager import HookManager
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
def test_hook_startup_index(tmp_path, monkeypatch):
    monkeypatch.setattr(HookManager, "_shared_restore_snapshots", {})
    monkeypatch.setattr(logger, "debug", lambda *args, **kwargs: None)
    paths = []
    for i in range(160):
        folder = tmp_path / f"plugin-{i}"
        folder.mkdir()
        rules = [{"hooks": [{"type": "command", "command": "echo test", "id": f"h{i}-{j}"}]} for j in range(12)]
        data = {"PreToolUse": rules[:8], "PostToolUse": rules[8:]}
        write_text_keep_eol(folder / "hooks.json", json.dumps({"hooks": data}))
        paths.append(folder)
    samples = []
    for _ in range(5):
        manager = HookManager.__new__(HookManager)
        manager._hooks = {}
        manager._skill_to_hooks = {}
        manager._hook_states = {}
        manager._hook_overrides = {}
        manager._config_watchers = {}
        start = perf_counter()
        for path in paths:
            assert manager.load_hooks_from_directory_flat(path, is_system_plugin=True) == 12
        samples.append((perf_counter() - start) * 1000)
        index = manager._skill_to_hooks.copy()
        manager._rebuild_skill_to_hooks()
        assert len(index) == len(paths) and manager._skill_to_hooks == index
    print(f"160 个插件注册 1920 条钩子，中位 {median(samples):.2f} ms")
