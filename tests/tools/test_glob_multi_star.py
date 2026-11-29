"""glob 多通配（多个 **）去重。

历史缺陷：entries_of 改 os.scandir 后递归时把 DirEntry 当 folder 传入，
seen 去重键 (folder, index) 以路径值为语义，而 DirEntry 按对象身份比较
（缓存被挤出后同一目录会重新 scandir 得到新对象），多 ** 模式会重复遍历
同一子树、同一文件被产出多次。用例保证兄弟目录数超过 entries_of 的
lru_cache(8)，让缓存必然被挤出。

遍历计数口径：直接数 _glob_paths 的产出条数（= 到达 last 段的次数）。
中间版本在本用例树上产出 72 条（36 唯一 ×2），修复版 36 条；scandir
调用数两版相同（74），不能用它区分，故以产出条数为准。
"""

from importlib import import_module

ft = import_module("plugins.system-core.tools.file_tools")

_DIRS = 12
_EXPECT = _DIRS * 3


def _build_tree(tmp_path):
    for i in range(_DIRS):
        base = tmp_path / f"d{i}"
        (base / "a" / "a").mkdir(parents=True)
        for rel in ("b.py", "a/b.py", "a/a/b.py"):
            (base / rel).write_text("x", encoding="utf-8")


def test_glob_multi_doublestar_has_no_duplicates(tmp_path):
    _build_tree(tmp_path)

    result = ft._glob_impl({"workdir": str(tmp_path)}, pattern="**/**/b.py", limit=500)

    assert result.success
    lines = result.content.splitlines()[1:]
    assert len(lines) == len(set(lines)), f"重复产出 {len(lines)} 行 / {len(set(lines))} 唯一"
    assert len(lines) == _EXPECT


def test_glob_multi_doublestar_visit_count(tmp_path):
    _build_tree(tmp_path)

    paths = list(ft._glob_paths(tmp_path, "**/**/b.py"))

    assert len(paths) == len(set(paths)) == _EXPECT


def test_glob_named_multi_doublestar_no_duplicates(tmp_path):
    _build_tree(tmp_path)

    result = ft._glob_impl({"workdir": str(tmp_path)}, pattern="**/a/**/b.py", limit=500)

    assert result.success
    lines = result.content.splitlines()[1:]
    assert len(lines) == len(set(lines)), f"重复产出 {lines}"
    assert sorted(lines) == sorted(
        f"d{i}/{rel}" for i in range(_DIRS) for rel in ("a/b.py", "a/a/b.py")
    )
