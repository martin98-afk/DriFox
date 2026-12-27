"""对照完整树遍历检查 Unicode 标识符、条件入口和导入审计。"""

import ast

import pytest

from drifox_zero.loaders import _ast_guard as guard


@pytest.mark.parametrize("name", ["modules", "ｍodules", "modᵘles", "moduleſ", "ｍｏｄｕｌｅｓ"])
@pytest.mark.parametrize(
    "body",
    [
        "import sys as runtime\ndef run():\n    runtime.{name}['example'] = None",
        "from sys import {name} as table\ntable.update({{'example': None}})",
    ],
)
def test_compatible_identifier_keeps_full_analysis(name, body):
    source = "# 中文说明\n" + body.format(name=name) + "\ndef register(reg): pass\n"
    tree = ast.parse(source)
    checked = guard.analyze_tree(tree, {"register"}, source)
    assert checked == guard.analyze_tree(tree, {"register"})
    assert checked.has_register and checked.writes


def test_chinese_docstring_keeps_entry_and_audit_without_tree_walk(monkeypatch):
    source = '"""工具说明，包含 🦊。"""\nimport socket\nif True:\n    def register(reg): pass\n'
    tree = ast.parse(source)
    expected = guard.analyze_tree(tree, {"register"})
    assert expected.has_register and expected.dangerous_imports == [(2, "socket")]
    monkeypatch.setattr(ast, "walk", lambda *_: pytest.fail("无需遍历函数体"))
    assert guard.analyze_tree(tree, {"register"}, source) == expected
