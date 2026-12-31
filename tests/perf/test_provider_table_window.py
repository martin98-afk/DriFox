"""真实 Servo 设置页。同步脚本包含强制排版，未计主进程到首帧合成耗时。"""

from statistics import median

import pytest

from tests.widgets.test_provider_model_interactions import model_list  # noqa: F401

pytestmark = pytest.mark.perf


def test_large_provider_table(model_list, qtbot):  # noqa: F811
    js = model_list
    js("""
        window.tableData = Array.from({length: 1200}, (_, i) => ({
            name: '模型-' + String(i).padStart(4,'0') + '-long-name'.repeat(5),
            enabled: i % 3 !== 0, meta:'128K 上下文', caps_action:'edit:' + i,
            badges:[{text:'视觉',tone:'vision'}], cost:{input:i}
        }));
        window.measureTable = action => {
            const start = performance.now();
            action();
            void document.body.offsetHeight;
            return performance.now() - start;
        };
    """)
    for title, action in (
        ("装入", "__setModels([]); __setModels(tableData)"),
        ("筛选", "toggle.click()"),
        ("排序", "document.querySelector('.model-head-name').click()"),
        ("全选或清空", "document.querySelector('.model-head-check').click()"),
    ):
        samples = []
        for _ in range(6):
            samples.append(js("measureTable(() => {" + action + "})"))
            qtbot.wait(40)
        assert js("document.querySelector('.plugins-summary').textContent.includes('1200')")
        print(f"1200 个模型{title}含排版，中位 {median(samples):.2f} ms，最大 {max(samples):.2f} ms")
    print("实际挂载行数", js("rows().length"))
    assert js("rows()[0].dataset.model.includes('1199')")


def test_provider_table_payload(qtbot):
    import json
    from time import thread_time_ns

    from plugins.qt_frontend.widgets.cards.settings.provider_edit_web_card import ProviderEditWebCard

    card = ProviderEditWebCard(provider_name="example", is_new=False, embedded_page=object())
    qtbot.addWidget(card)
    names = [f"example-model-{i:04d}" for i in range(1200)]
    card._models = names
    events = []
    card._section.call_js = lambda *args: events.append(json.dumps(args, ensure_ascii=False))
    catalog, batch = [], []
    for i in range(8):
        card._caps_cache.clear()
        start = thread_time_ns()
        rows = card._model_items()
        catalog.append((thread_time_ns() - start) / 1e6)
        assert [row["name"] for row in rows] == names
        op = "enable" if i % 2 else "disable"
        action = "pe:model:batch:" + op + ":" + json.dumps(names[::2])
        start = thread_time_ns()
        card._dispatch(action)
        batch.append((thread_time_ns() - start) / 1e6)
        assert card._disabled == (set() if i % 2 else set(names[::2]))
    print(
        f"1200 个模型构造数据 CPU 中位 {median(catalog[1:]):.2f} ms，"
        f"600 项批量切换含序列化 {median(batch[1:]):.2f} ms，末次传输 {len(events[-1].encode())} 字节"
    )
