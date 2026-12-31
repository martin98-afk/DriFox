"""启动时只展开实际导入、源码未变的界面子模块。"""

from concurrent.futures import ThreadPoolExecutor
from types import CodeType

from plugins.extension_host.loaders import tool_preflight as prep
from tools.eol_guard import write_text_keep_eol


def test_startup_child_validates_before_unpacking(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "_pending", {})
    folder = tmp_path / "ui"
    folder.mkdir()
    write_text_keep_eol(folder / "__init__.py", "")
    files = [folder / f"panel_{i}.py" for i in range(4)]
    for file in files:
        write_text_keep_eol(file, "value = 42\n#" + "x" * 36_000)

    def prepare():
        try:
            prep.prepare_ui_startup([tmp_path])
        finally:
            prep.close_compiler()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(prepare).result(timeout=15)
    assert all(type(prep._pending[path].code) is bytes for path in files)

    valid, changed, expired, corrupt = files
    code = prep.take_child_code(valid, valid.read_bytes())
    assert isinstance(code, CodeType) and code.co_filename == str(valid)
    scope = {}
    exec(code, scope)
    assert scope["value"] == 42
    assert prep.take_child_code(valid, valid.read_bytes()) is None
    # 损坏的占位值不能在核对源码和时限之前展开。
    prep._pending[changed] = prep._pending[changed]._replace(code=b"invalid")
    prep._pending[expired] = prep._pending[expired]._replace(code=b"invalid", expires=0)
    assert prep.take_child_code(changed, changed.read_bytes().replace(b"42", b"43")) is None
    assert prep.take_child_code(expired, expired.read_bytes()) is None
    prep._pending[corrupt] = prep._pending[corrupt]._replace(code=b"invalid")
    assert prep.take_child_code(corrupt, corrupt.read_bytes()) is None
    assert not prep._pending
