"""项目头像缩写应容忍纯分隔符并保持多语言名称的原有规则。"""

import pytest

from plugins.foundation.utils.project_meta import extract_project_initials


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("", "??"),
        ("___", "??"),
        ("-", "??"),
        ("   ", "??"),
        ("_- _", "??"),
        ("__hello_world__", "HW"),
        ("OpenAIChat", "OC"),
        ("FooBAR", "FB"),
        ("中文English", "中"),
        ("APP项目", "项"),
        ("x", "X"),
        ("NASA", "NA"),
    ],
)
def test_project_initials(name, expected):
    assert extract_project_initials(name) == expected
