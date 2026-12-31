"""首窗只回收自己推测会用到的模块，不能覆盖其它版本或占用热更新的预算。"""

import threading
from concurrent.futures import ThreadPoolExecutor

from plugins.extension_host.host import PluginHostService
from plugins.extension_host.loaders import tool_preflight as prep
from tools.eol_guard import write_text_keep_eol as write


def test_first_window_releases_predictions_and_rejects_late_result(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "_pending", {})
    host = PluginHostService.__new__(PluginHostService)
    host._watcher_baseline_finish = host._watcher_baseline_until = 0.0
    batch = host._ui_compile_batch = threading.Event()
    queued, replaced, late = (tmp_path / f"{name}.py" for name in ("queued", "edited", "late"))
    for path in (queued, replaced, late):
        write(path, "value = 1")
    ready, resume = threading.Event(), threading.Event()

    def prepare():
        with prep.startup_compiler(batch):
            for path in (queued, replaced):
                prep._prepare_child(path, tmp_path)
            ready.set()
            assert resume.wait(5)
            prep._prepare_child(late, tmp_path)

    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(prepare)
        try:
            assert ready.wait(5)
            assert all(item.batch is batch for item in prep._pending.values())
            write(replaced, "value = 2")
            prep._prepare_child(replaced, tmp_path)
            host.finish_watcher_baseline()
            host.finish_watcher_baseline()
        finally:
            resume.set()
        worker.result(timeout=5)
    assert batch.is_set()
    assert set(prep._pending) == {replaced}
    scope = {}
    code = prep.take_child_code(replaced, replaced.read_bytes())
    assert code is not None
    exec(code, scope)
    assert scope["value"] == 2


def test_prediction_cannot_displace_pending_reload(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "_pending", {})
    first = tmp_path / "live.py"
    other = tmp_path / "panel.py"
    for path in (first, other):
        write(path, "version = 1")
    monkeypatch.setattr(prep, "_MAX_PENDING_BYTES", first.stat().st_size)
    prep._prepare_child(first, tmp_path)
    item = prep._pending[first]
    batch = threading.Event()
    with prep.startup_compiler(batch):
        prep._prepare_child(first, tmp_path)
        prep._prepare_child(other, tmp_path)
        assert prep._pending == {first: item}
        assert prep._pending[first] is item
    prep.finish_startup(batch)
    assert prep._pending[first] is item
