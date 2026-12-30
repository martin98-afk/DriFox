"""只计当前进程的局部开销，端到端占用另用 test_history_switch_soak 观察。"""

import gc
import json
import tracemalloc
import zlib
from statistics import median
from time import perf_counter

import pytest
from drifox_zero.distribution import bundled, root
from drifox_zero.loaders._source_snapshot import pack_source, unpack_source
from markdown import Markdown

from plugins.conversation_engine.core.modelmeta import models_dev_sync
from plugins.qt_frontend.widgets.card_markdown import new_card_markdown

pytestmark = pytest.mark.perf


def test_inline_render():
    sentence = "指标 **耗时**、`v[0] < v[1]`，第二个 **数值**、`f(x)`。"
    parser = new_card_markdown()
    reference = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html")
    for name, text in [
        ("单行", sentence * 600),
        ("流式未闭合", sentence * 600 + "**未结束"),
        ("多段", (sentence + "\n\n") * 1200),
        ("列表", ("- " + sentence + "\n") * 900),
        ("表格", "|字段|类型|\n|---|---|\n" + ("|" + sentence + "|`str`|\n") * 600),
    ]:
        expected = reference.reset().convert(text)
        samples = []
        for _ in range(9):
            start = perf_counter()
            result = parser.reset().convert(text)
            samples.append((perf_counter() - start) * 1000)
            assert result == expected
        print(f"{name} {len(text)} 字符，中位 {median(samples[2:]):.2f} ms")


def _memory(operation):
    if tracemalloc.is_tracing():
        pytest.skip("已有内存跟踪器，不能隔离本次分配")
    gc.collect()
    tracemalloc.start()
    try:
        operation()
        gc.collect()
        return tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()


def test_idle_parser_retention():
    parser = new_card_markdown()
    parser.convert("预热 **加粗**")
    source = "".join(f"第{i}行 **加粗** 和 [链接](https://example.org/{i})\n\n" for i in range(6000))
    source += "~~~text\n" + "🦊问答\n" * 50000 + "~~~\n"
    retained, peak = _memory(lambda: parser.reset().convert(source))
    print(f"复用解析器留存 {retained} B，峰值 {peak} B")
    assert retained < peak // 4


def test_catalog_write_memory(tmp_path):
    models = {
        f"模型-{i}": {
            "input": 0.00113,
            "cost": {"input": 1.0, "output": 2.0, "cache_read": 0.3},
            "name": f"模型-{i}",
            "supports_vision": True,
            "note": "文本内容" * 40,
            "context": 123456,
        }
        for i in range(4000)
    }
    data = dict(
        model_capabilities=models, model_capabilities_partitioned={"p": models}, provider_models={"p": list(models)}
    )
    path = tmp_path / "cache.json"
    models_dev_sync._save_cache(data, path)
    _, peak = _memory(lambda: models_dev_sync._save_cache(data, path))
    expected = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert path.read_bytes() == expected
    print(f"模型缓存 {len(expected)} B，写入峰值 {peak} B")
    assert peak < len(expected)


def test_plugin_snapshot_size():
    # 只读取分发清单中的源码，不注册监听器或修改正在运行的回合快照。
    paths = set()
    for name, manifest in bundled().items():
        directory = root() / "plugins" / name
        for item in (*manifest.get("reload_paths", {}), "services"):
            base = directory / item
            files = base.rglob("*.py") if base.is_dir() else (base,)
            for path in files:
                if (
                    path.suffix == ".py"
                    and path.is_file()
                    and not path.is_symlink()
                    and path.resolve().is_relative_to(directory)
                ):
                    paths.add(path)
    assert paths
    raw = old = new = 0
    for path in paths:
        data = path.read_bytes()
        packed = pack_source(data)
        assert unpack_source(packed) == data
        raw += len(data)
        old += len(zlib.compress(data, 1))
        new += len(packed)
    print(f"快照 {len(paths)} 份，原文 {raw} B，zlib-1 {old} B，当前 {new} B")
    assert new < old
