"""首窗结束后只可复用短期、未改变的编译结果。"""

import threading
from types import SimpleNamespace

import pytest

from plugins.extension_host.loaders import tool_preflight as prep
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def prepare(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "_pending", {})
    monkeypatch.setattr(prep, "_panels", {})
    monkeypatch.setattr(prep, "time", SimpleNamespace(monotonic=lambda: 10.0))

    def compile_child(raw, filename, *, packed):
        assert packed
        return prep._compile_bytes(raw, filename, 0)

    monkeypatch.setattr(prep, "_compile_child", compile_child)

    def start(count):
        batch = threading.Event()
        paths = []
        with prep.startup_compiler(batch):
            for i in range(count):
                path = tmp_path / f"child_{i}.py"
                write(path, f"value = {i}\n")
                prep._prepare_child(path, tmp_path, packed=True)
                paths.append(path)
        return batch, paths

    return start


def test_pending_and_finished_panel_reuse_exact_source_once(prepare):
    batch, (early, late, changed, shorter, corrupt) = prepare(5)
    code = prep.take_child_code(early, early.read_bytes())
    assert code is not None and code.co_filename == str(early)
    prep.finish_startup(batch)
    assert not prep._pending and early not in prep._panels
    code = prep.take_child_code(late, late.read_bytes())
    assert code is not None and code.co_filename == str(late)
    scope = {}
    exec(code, scope)
    assert scope["value"] == 1
    assert prep.take_child_code(late, late.read_bytes()) is None
    assert prep.take_child_code(changed, changed.read_bytes().replace(b"2", b"4")) is None
    assert prep.take_child_code(changed, changed.read_bytes()) is None
    assert prep.take_child_code(shorter, shorter.read_bytes()[:-1]) is None
    expires, saved = prep._panels[corrupt]
    prep._panels[corrupt] = (expires, saved._replace(payload=b"broken"))
    assert prep.take_child_code(corrupt, corrupt.read_bytes()) is None
    assert not prep._panels


def test_panels_obey_budget_expiry_and_reload_priority(prepare, monkeypatch):
    batch, paths = prepare(5)
    sizes = []
    for path in paths:
        code = prep._pending[path].code
        assert isinstance(code, prep._PanelCode)
        sizes.append(len(code.payload))
    budget = sum(sorted(sizes)[:3])
    monkeypatch.setattr(prep, "_MAX_PANEL_BYTES", budget)
    prep.finish_startup(batch)
    assert sum(len(code.payload) for _, code in prep._panels.values()) == budget
    updated, expired, idle = prep._panels
    write(updated, "value = 999")
    prep._prepare_child(updated, updated.parent, packed=True)
    assert updated not in prep._panels
    code = prep.take_child_code(updated, updated.read_bytes())
    assert code is not None
    scope = {}
    exec(code, scope)
    assert scope["value"] == 999
    monkeypatch.setattr(prep.time, "monotonic", lambda: 11.0 + prep._PANEL_AGE)
    assert prep.take_child_code(expired, expired.read_bytes()) is None
    assert idle in prep._panels
    prep.expire_pending()
    assert not prep._panels
