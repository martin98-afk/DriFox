"""对照标准库遍历，检查深层作用域、别名、重赋值与模块表清理的判定顺序。"""

import ast

import pytest

from drifox_zero.loaders import _ast_guard as guard


@pytest.mark.parametrize("removals", [False, True])
@pytest.mark.parametrize(
    "source",
    [
        """
import sys as runtime
from sys import modules as table
MODULE = "feature"
async def run(key):
    table[MODULE] = key
    return [runtime.modules.update({"feature": value}) for value in (1, 2)]
if flag:
    def register(reg):
        runtime.modules.setdefault("feature", reg)
        del table["feature"]
""",
        """
import sys
MODULE = "feature"
class Owner:
    def run(self, MODULE):
        sys.modules[MODULE] = self
        sys.modules.pop("temporary")
    def register(self):
        sys.modules.clear()
""",
        """
from sys import ｍodules as table
import sys
def wrapper(cb=lambda: table.update({"nested": 1})):
    match cb:
        case [first, *rest] if first:
            table["result"] = rest
        case _:
            sys.modules = {}
def register(reg):
    return f"{table.setdefault('message', reg)}"
""",
        """
import sys
MODULE = "name"
def run():
    global MODULE
    MODULE = "other"
    sys.modules[MODULE] = 1
    try:
        table = {**other, None: None}
    except Exception:
        sys.modules.__delitem__("old")
""",
    ],
)
def test_module_access_decisions_match_stdlib_walk(monkeypatch, source, removals):
    tree = ast.parse(source)
    expected_nodes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.Name, ast.arg, ast.Import, ast.ImportFrom, ast.Call, ast.Subscript, ast.Attribute))
    ]
    assert list(guard._module_access_nodes(tree)) == expected_nodes
    actual = guard._scan_module_tree(tree, {"register"}, source, check_removals=removals)
    monkeypatch.setattr(guard, "_module_access_nodes", ast.walk)
    assert actual == guard._scan_module_tree(tree, {"register"}, source, check_removals=removals)
    assert actual[0]
