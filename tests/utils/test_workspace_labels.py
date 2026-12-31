"""同名工作区继续编号，显式带数字的名称也要参与去重。"""

from plugins.foundation.utils.app_paths import workspace_labels


def test_casefolded_collisions_and_preexisting_suffixes():
    roots = ["a/Lib", "b/lib (2)", "c/LIB", "d/lib", "e/Lib (2)", "f/LiB (5)", "g/LIB"]
    labels = list(workspace_labels(iter(roots)))
    assert [root for _, root in labels] == roots
    assert [name for name, _ in labels] == ["Lib", "lib (2)", "LIB (3)", "lib (4)", "Lib (2) (2)", "LiB (5)", "LIB (6)"]


def test_many_same_names_preserve_binding_order():
    roots = [f"project-{i}/src" for i in range(500)]
    assert list(workspace_labels(roots)) == [
        ("src" if index == 1 else f"src ({index})", root) for index, root in enumerate(roots, 1)
    ]
