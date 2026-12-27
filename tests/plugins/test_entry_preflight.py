"""相同的同步 / 监听 / 缓存路径只接纳模块入口，不复用旧授权。"""

import pytest

from drifox_zero.loaders import _ast_guard as guard
from plugins.extension_host.loaders import tool_preflight
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.parametrize(
    "snippet",
    [
        "import sys as runtime\nruntime.modules['probe'] = None",
        "from sys import modules as modules_map\nmodules_map.update({'probe': None})",
        "import sys\nsys.modules.setdefault('probe', None)",
        "import sys\nsys.modules['probe']: object = None",
        "import sys\nsys.modules = {}",
        "import sys\nsys.modules.clear()",
        "import sys\nsys.ｍodules['probe'] = None",
    ],
)
def test_direct_writes_rechecked_for_both_loaders_and_warm_analysis(tmp_path, snippet):
    source = snippet + "\ndef register(registry): pass\n" + "# padding\n" * 500
    path = tmp_path / "tools/entry.py"
    path.parent.mkdir()
    write(path, source)
    tool_preflight.prepare_changes([(2, str(path))])
    assert tool_preflight.take_code(path, source) is not None
    for _ in range(2):
        result = guard.guard_plugin_module_once(source, path)
        assert not result.ok and result.has_register and result.rejected_writes
        assert not guard.guard_plugin_module(source, path)


@pytest.mark.parametrize("outer", ["class Helper:", "def factory():"])
def test_nested_function_does_not_authorize_execution(tmp_path, outer):
    source = outer + "\n    def register(registry): pass\n"
    assert not guard.has_register_function(source)
    assert not guard.guard_plugin_module_once(source, tmp_path / "helper.py").ok
    assert not guard.guard_plugin_module(source, tmp_path / "helper.py")


def test_clean_entry_still_checks_imports_and_function_scope(tmp_path):
    source = "import socket\nif True:\n    def register(r): pass\n"
    result = guard.guard_plugin_module_once(source, tmp_path / "entry.py")
    assert result.ok and result.dangerous_imports == [(1, "socket")]
    changed = source + "        import sys as runtime\n        runtime.modules.update({'probe': 1})\n"
    assert not guard.guard_plugin_module_once(changed, tmp_path / "entry.py").ok


@pytest.mark.parametrize(
    "snippet",
    [
        "KEY='app'\nsys.modules[KEY]=None\nKEY='owned'",
        "KEY='owned'\ndef update(KEY): sys.modules[KEY]=None",
        "KEY='owned'\nif flag: KEY='app'\nsys.modules[KEY]=None",
    ],
)
def test_ambiguous_module_key_is_not_authorized_by_a_literal(snippet):
    assert guard.contains_sys_modules_mutation("import sys\n" + snippet, ["owned"])


def test_plugin_may_not_overwrite_foreign_child_even_when_root_is_free(tmp_path, monkeypatch):
    import sys
    from types import ModuleType

    source = "import sys\nsys.modules['owned.child'] = None"
    assert not guard.contains_sys_modules_mutation(source, ["owned"], tmp_path)
    monkeypatch.setitem(sys.modules, "owned.child", ModuleType("owned.child"))
    assert guard.contains_sys_modules_mutation(source, ["owned"], tmp_path)
