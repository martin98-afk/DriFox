"""相同工作负载下的 Python 分配峰值与页面脚本传输量。"""

import gc
import hashlib
import json
import tracemalloc
from statistics import median
from timeit import repeat

import pytest

from plugins.conversation_engine.contracts.context_policy import prefix_digest, user_text
from plugins.conversation_engine.core.context.view import _msg_fingerprint
from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

pytestmark = pytest.mark.perf


def _measure(fn):
    elapsed = median(repeat(fn, number=1, repeat=5)) * 1000
    if tracemalloc.is_tracing():
        pytest.skip("需要独占 tracemalloc 以测量单次分配峰值")
    gc.collect()
    tracemalloc.start()
    try:
        value = fn()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return value, elapsed, peak


def test_multimodal_checkpoint():
    content = [
        {"type": "text", "text": "帮忙检查这张图片🦊"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "AQID" * 2_000_000}},
    ]
    history = [{"role": "user", "content": content}]
    fields = ("user", content, None, [], None, None, "")

    def prior():
        data = json.dumps(fields, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(data.encode()).hexdigest()

    old, before, full = _measure(prior)
    new, after, chunked = _measure(lambda: prefix_digest(history, 1))
    print(f"checkpoint {before:.2f} -> {after:.2f} ms, peak {full:,} -> {chunked:,} B")
    assert old == new
    assert chunked < full / 10


def test_parameter_projection():
    messages = [
        {"role": "user", "content": "问题", "params": {"a": [1, "资料" * 8000 + str(i)], "b": [2, "🦊" * 8000]}}
        for i in range(160)
    ]
    old, before, full = _measure(lambda: [user_text(msg, "") for msg in messages])
    new, after, parts = _measure(lambda: [_msg_fingerprint(msg) for msg in messages])
    assert old == ["\n\n".join(fp[2]) for fp in new]
    print(f"parameters {before:.2f} -> {after:.2f} ms, peak {full:,} -> {parts:,} B")
    assert parts < full / 10


def test_theme_preview_delivery(qapp):
    values = [str(i) for i in range(40)]
    image = "data:image/png;base64," + "AQID" * 32000
    page = SettingsWebPage.__new__(SettingsWebPage)
    options = [{"value": value, "image": ""} for value in values]
    page.__dict__["_schema"] = {"sections": [{"rows": [{"key": "theme_style", "options": options}]}]}
    sizes = []
    page.__dict__["_run_js"] = lambda script: sizes.append(len(script.encode()))
    for value in values:
        page.set_swatch_image("theme_style", value, image)
    separate = sum(sizes)
    sizes.clear()
    for option in options:
        option["image"] = ""
    page.set_swatch_images("theme_style", values, image)
    print(f"shared preview {separate:,} -> {sum(sizes):,} B")
    assert len(sizes) == 1 and sum(sizes) < separate / 30
    assert all(option["image"] == image for option in options)
