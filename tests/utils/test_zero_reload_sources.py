"""隔离桌面验收只使用临时目录中的运行时，不依赖可编辑安装。"""

from contextlib import nullcontext

import pytest

from tools.eol_guard import write_text_keep_eol as write
from tools.verify_zero_reload import verify


@pytest.mark.parametrize("snapshot_coding", [False, True])
def test_zero_reload_stages_local_runtime_modules(tmp_path, snapshot_coding):
    (tmp_path / "plugins").mkdir()
    if snapshot_coding:
        package = tmp_path / "drifox_coding"
        package.mkdir()
        write(package / "__init__.py", "snapshot = True")
    write(
        tmp_path / "main.py",
        """import json
from importlib.util import find_spec
from pathlib import Path

import drifox_coding
from tools.eol_guard import write_text_keep_eol

for name in ("drifox_zero", "drifox_coding", "fox_runtime"):
    assert Path(find_spec(name).origin).resolve().parent == Path.cwd() / name
write_text_keep_eol("result.json", json.dumps({"snapshot": getattr(drifox_coding, "snapshot", False)}))
""",
    )
    result = verify(application_root=tmp_path, scenario=lambda *_: nullcontext())
    assert result == {"snapshot": snapshot_coding}
