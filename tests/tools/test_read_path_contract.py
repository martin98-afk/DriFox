"""读文件工具的缺参不能隐式触发工作目录枚举。"""

from pathlib import Path

import pytest

from drifox_coding.files import _read_impl


@pytest.mark.parametrize("arguments", [{}, {"path": ""}, {"path": None}, {"path": False}, {"path": []}])
def test_read_requires_path(tmp_path, arguments):
    (tmp_path / "unrelated.txt").touch()
    result = _read_impl({"workdir": tmp_path, "_read_memo": True}, **arguments)
    assert not result.success and "path" in result.error
    assert not result.content


@pytest.mark.parametrize("path", [".", Path(".")])
def test_read_explicit_directory_still_lists_entries(tmp_path, path):
    (tmp_path / "listed.txt").touch()
    result = _read_impl({"workdir": tmp_path}, path=path)
    assert result.success and "listed.txt" in result.content
