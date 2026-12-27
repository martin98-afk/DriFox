"""供应商模型管理。使用合成目录和实际 Servo 设置页。"""

from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest

from tests.widgets.test_provider_inline_flow import _provider_card
from tests.widgets.test_provider_model_interactions import model_list  # noqa: F401

pytestmark = pytest.mark.perf


def test_candidate_lookup(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_web_card as mod

    card, _ = _provider_card(monkeypatch)
    qtbot.addWidget(card)
    names = [f"model-{i:04d}" for i in range(6000)]
    card._models = names[:2000]
    card._fetched_models = names[2500:5000]
    card._filtered_out_models = names[4000:]
    merged = {card._provider_type: names[:3000]}
    monkeypatch.setattr(mod, "constants", SimpleNamespace(get_merged_provider_models=lambda: merged))
    times = []
    for _ in range(7):
        start = perf_counter()
        candidates = card._candidates()
        times.append((perf_counter() - start) * 1000)
        assert [row["name"] for row in candidates] == names[2000:]
    print(f"候选合并中位 {median(times):.3f} ms")


def test_update_one_model(model_list):  # noqa: F811
    js = model_list
    js("""
        window.models = Array.from({length: 160}, (_, i) => ({
            name: '模型-' + i + '-very-long-name'.repeat(8), enabled: true, meta: '128K'
        }));
        __setModels(models);
    """)
    times = []
    for i in range(15):
        sample = js(f"""
            (() => {{
                models[35].enabled = {str(bool(i % 2)).lower()};
                const next = JSON.parse(JSON.stringify(models));
                const start = performance.now();
                __setModels(next);
                document.body.offsetHeight;
                const duration = performance.now() - start;
                return [duration, rows().length, rows()[35].querySelector('.switch').getAttribute('aria-checked')];
            }})()
        """)
        assert sample[1:] == [160, str(bool(i % 2)).lower()]
        times.append(sample[0])
    print(f"单行开关更新含整页布局中位 {median(times):.3f} ms")
