# -*- coding: utf-8 -*-
"""
glob 工具回归测试（工具插件化后：直接测插件 _glob_impl，避免启动后台线程）

覆盖标准 glob 语义（glob.glob recursive=True 保证）：
- '*' 只匹配单个目录层级，不跨路径分隔符
- '**' 匹配零个或多个目录层级
- 精确文件名模式不得误匹配子目录同名文件
- Windows 反斜杠路径/模式兼容
- 与标准 glob.glob(recursive=True) 结果一致

运行方式: python -m pytest tests/file_tools_glob_test.py -v
"""
import glob as std_glob
import os
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from plugins.tool_backend.loaders.plugin_tool_loader import load_plugin_tools
from plugins.tool_backend.toolkit.registry import ToolRegistry


@pytest.fixture(scope="session")
def glob_impl():
    """加载系统插件，返回 glob 工具 impl（直接调用，不创建 ToolResources → 不启动后台线程）"""
    ToolRegistry.reset_instance()
    load_plugin_tools()
    reg = ToolRegistry.get_instance().get("glob")
    assert reg is not None, "glob 工具未注册"
    return reg.impl


@pytest.fixture()
def tree_env(tmp_path: Path):
    """构造目录树：a.txt、b.py、sub/c.txt、sub/deep/d.py、sub/e.md"""
    (tmp_path / "a.txt").write_text("x")
    (tmp_path / "b.py").write_text("x")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "c.txt").write_text("x")
    (sub / "deep").mkdir()
    (sub / "deep" / "d.py").write_text("x")
    (sub / "e.md").write_text("x")
    return tmp_path


def _exec(glob_impl, root: Path, pattern: str, path: str = "."):
    """执行 glob impl（返回 ToolResult）"""
    return glob_impl(tool_ctx={"workdir": str(root)}, pattern=pattern, path=str(Path(path)))


def _norm_result(r, root: Path) -> set:
    """ToolResult → 归一化匹配集合（相对 root 路径，无匹配 → 空集）"""
    if not r.success:
        return {"ERROR: " + r.error}
    content = str(r.content)
    if "未找到匹配" in content:
        return set()
    lines = content.splitlines()[1:]  # 跳过 "找到 N 个文件:"
    result = set()
    for ln in lines:
        try:
            rel = str(Path(ln).resolve().relative_to(root)).replace("\\", "/")
        except ValueError:
            rel = ln.replace("\\", "/")
        result.add(rel)
    return result


# ── 集成：glob 工具与标准 glob.glob(recursive=True) 一致 ──


@pytest.mark.parametrize(
    "pattern,path",
    [
        ("*.txt", "."),
        ("**/*.txt", "."),
        ("*.py", "."),
        ("**/*.py", "."),
        ("sub/*.txt", "."),
        ("**/c.txt", "."),
        ("e.md", "."),
        ("**/*.md", "."),
        ("**/*.py", "sub"),
        ("*.txt", "sub"),
    ],
)
def test_glob_matches_std_glob(glob_impl, tree_env, pattern: str, path: str):
    root = tree_env
    base = (root / path).resolve()
    std = sorted(
        str(Path(p).resolve().relative_to(root)).replace("\\", "/")
        for p in std_glob.glob(str(base / pattern), recursive=True)
        if Path(p).is_file()
    )
    r = _exec(glob_impl, root, pattern, path)
    got = sorted(_norm_result(r, root))
    assert got == std, f"pattern={pattern!r} path={path!r}: got={got} std={std}"


def test_glob_star_not_cross_dir(glob_impl, tree_env):
    """'*' 不跨目录：*.txt 只匹配根目录 txt，不匹配 sub/c.txt"""
    root = tree_env
    r = _exec(glob_impl, root, "*.txt", ".")
    got = _norm_result(r, root)
    assert "a.txt" in got
    assert not any("sub/c.txt" in g for g in got), f"* 跨目录误匹配: {got}"


def test_glob_exact_name_no_subdir_leak(glob_impl, tree_env):
    """精确文件名模式不得匹配子目录同名文件"""
    root = tree_env
    r = _exec(glob_impl, root, "e.md", ".")
    got = _norm_result(r, root)
    assert "sub/e.md" not in got


def test_glob_windows_backslash(glob_impl, tree_env):
    """Windows 反斜杠模式兼容：sub\\*.txt"""
    root = tree_env
    r = _exec(glob_impl, root, "sub\\*.txt", ".")
    got = _norm_result(r, root)
    assert "sub/c.txt" in got, f"反斜杠模式未匹配: {got}"


def test_glob_double_star_cross_level(glob_impl, tree_env):
    """'**' 跨层级：**/*.txt 匹配 sub/c.txt"""
    root = tree_env
    r = _exec(glob_impl, root, "**/*.txt", ".")
    got = _norm_result(r, root)
    assert "sub/c.txt" in got, f"** 未跨层级匹配: {got}"


def test_glob_and_list_round_trip_all_pages(glob_impl, tmp_path):
    from importlib import import_module
    ft = import_module("plugins.system-core.tools.file_tools")
    for name in ["b.py", "A.py", "a1.py", "c.py"]:
        (tmp_path / name).touch()
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "ignored.py").touch()
    ctx = {"workdir": str(tmp_path)}
    for tool, args, expected in [
        (glob_impl, {"pattern": "**/*.py"}, ["A.py", "a1.py", "b.py", "c.py"]),
        (ft._list_impl, {}, ["[DIR] node_modules", "A.py", "a1.py", "b.py", "c.py"]),
    ]:
        seen = []
        while True:
            result = tool(ctx, **args, offset=len(seen), limit=2)
            header, *rows = result.content.splitlines()
            seen.extend(rows)
            if "has_more=false" in header:
                break
            assert f"next_offset={len(seen)}" in header
        assert seen == expected
        assert not tool(ctx, **args, offset=-1).success


def test_scan_repo_honors_depth_and_overflow(tree_env):
    from importlib import import_module
    ft = import_module("plugins.system-core.tools.file_tools")
    ctx = {"workdir": str(tree_env)}
    assert "sub/deep/d.py" not in ft._scan_repo_impl(ctx, max_depth=2).content
    assert "sub/deep/d.py" in ft._scan_repo_impl(ctx, max_depth=3).content
    assert len(ft._scan_repo_impl(ctx, max_depth=0).content.splitlines()) == 1
    page = ft._scan_repo_impl(ctx, max_entries=2).content.splitlines()
    assert len(page) == 4 and "max_entries" in page[-1]


def test_glob_max_entries_soft_truncates_with_notice(glob_impl, tree_env):
    """目录项超过 max_entries 时返回已扫描部分并标注不完整，不再报 scan_limit。"""
    ctx = {"workdir": str(tree_env)}
    whole = glob_impl(ctx, pattern="**/*", max_entries=100)
    assert whole.success and "结果不完整" not in whole.content

    cut = glob_impl(ctx, pattern="**/*", max_entries=2)
    assert cut.success and "结果不完整" in cut.content and "max_entries=2" in cut.content
    assert cut.data["truncated"] is True
    whole_paths = set(whole.content.splitlines()[1:])
    cut_paths = set(cut.content.splitlines()[1:-1])
    assert cut_paths and cut_paths <= whole_paths and len(cut_paths) < len(whole_paths)

    structured = glob_impl({"workdir": str(tree_env), "structured_result": True}, pattern="**/*", max_entries=2)
    assert structured.data["truncated"] is True and structured.data["items"] == sorted(cut_paths)
