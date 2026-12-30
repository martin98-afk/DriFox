"""热重载与图片恢复的常驻内存回归。"""

import base64
import gc
import os
import weakref
from collections import OrderedDict
from sys import getsizeof

from plugins.conversation_engine.core.hooks.hook_manager import HookWorker
from plugins.session_storage.store import session_repository as repo
from tools.eol_guard import write_text_keep_eol


def test_hook_revisions_release_module_globals(tmp_path, monkeypatch):
    monkeypatch.setattr(HookWorker, "_relative_func_cache", {})
    config = str(tmp_path / "hooks.json")
    module = tmp_path / "handler.py"
    refs = []
    for version in range(50):
        write_text_keep_eol(module, f"def run(): return {version}\n")
        stamp = 1700000000 + version
        os.utime(module, (stamp, stamp))
        run = HookWorker._import_relative_function(".handler:run", config)
        assert run is not None and run() == version
        assert HookWorker._import_relative_function(".handler:run", config) is run
        refs.append(weakref.ref(run))
    gc.collect()
    assert sum(ref() is not None for ref in refs) == 1
    assert HookWorker._clear_relative_func_cache({config}) == 1
    assert not HookWorker._relative_func_cache


def test_unload_during_import_does_not_restore_handler(tmp_path, monkeypatch):
    monkeypatch.setattr(HookWorker, "_relative_func_cache", {})
    config = str(tmp_path / "hooks.json")
    write_text_keep_eol(
        tmp_path / "handler.py",
        "from plugins.conversation_engine.core.hooks.hook_manager import HookWorker\n"
        "HookWorker._clear_relative_func_cache()\ndef run(): return 42\n",
    )
    run = HookWorker._import_relative_function(".handler:run", config)
    assert run is not None and run() == 42
    assert not HookWorker._relative_func_cache


def test_revive_budget_keeps_response_and_isolates_sources(tmp_path, monkeypatch):
    cache = OrderedDict()
    monkeypatch.setattr(repo, "_REVIVE_CACHE", cache)

    def revive(root, mime):
        ref = {"session_id": "test", "file": "file.png", "meta": mime}
        messages = [{"content": [{"type": "image_ref", "image_ref": ref}]}]
        return repo.revive_vision_image_refs(messages, root)[0]["content"][0]["image_url"]["url"]

    for i in range(2):
        root = tmp_path / str(i)
        path = root / "screenshots" / "persisted" / "test" / "file.png"
        path.parent.mkdir(parents=True)
        data = bytes([i]) * 1024
        path.write_bytes(data)
        os.utime(path, (1700000000, 1700000000))
        encoded = base64.b64encode(data).decode()
        for mime in ("image/png", "image/gif"):
            expected = f"data:{mime};base64,{encoded}"
            assert revive(root, mime) == expected
    assert len(cache) == 4
    cache.clear()
    monkeypatch.setattr(repo, "_REVIVE_CACHE_BYTES", getsizeof(expected))
    assert revive(root, "image/png").endswith(encoded)
    assert revive(root, "image/gif") == expected
    assert list(cache.values()) == [expected]
    monkeypatch.setattr(repo, "_REVIVE_CACHE_BYTES", 1)
    assert revive(root, "image/png").endswith(encoded)
    assert list(cache.values()) == [expected]


def test_omitted_images_release_payloads_and_keep_scanning(tmp_path, monkeypatch):
    from plugins.session_storage.utils import image_utils

    class Payload(str):
        pass

    refs = []

    def track(uri):
        # 恢复下一张图时，之前省略的原文已经释放，仅最新一张仍由消息持有。
        assert sum(ref() is not None for ref in refs) <= 1
        value = Payload(uri)
        refs.append(weakref.ref(value))
        return value

    monkeypatch.setattr(image_utils, "compress_data_uri", track)
    monkeypatch.setattr(repo, "_REVIVE_CACHE_BYTES", 0)
    directory = tmp_path / "screenshots" / "persisted" / "s"
    directory.mkdir(parents=True)
    names = ["small", *map(str, range(30)), "0", "latest"]
    blocks = []
    for name in names:
        (directory / name).write_bytes(b"x" if name in {"small", "latest"} else b"x" * 1000)
        blocks.append({"type": "image_ref", "image_ref": {"file": name, "session_id": "s"}})

    repo.revive_vision_image_refs([{"content": blocks}], tmp_path, max_total_bytes=60)
    assert blocks[0]["type"] == blocks[-1]["type"] == "image_url"
    assert all("图片已省略" in block["text"] for block in blocks[1:-1])
    assert len(refs) == len(set(names))
    assert sum(ref() is not None for ref in refs) == 2
