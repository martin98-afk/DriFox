"""用相同内容重复操作。耗时用于同机对照，回归约束只检查显示结果和状态。"""

from statistics import median
from time import perf_counter_ns, thread_time_ns

import pytest
from PyQt5.QtCore import Qt

pytestmark = pytest.mark.perf


def test_history_middle_edit_to_visible_tail(qtbot, qapp):
    from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit

    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(640, 50)
    edit.show()
    qapp.processEvents()
    row = "中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz" * 2 + "\n"
    history = [row * 1750 + f"分析 🥕 {i}\n" * (1 + i % 3) + row * 3250 + "结论" for i in range(10)]
    edit.load_history(history)
    doc = edit.document()
    assert doc is not None
    viewport = edit.viewport()
    assert viewport is not None
    samples = []
    for expected in history:
        start = perf_counter_ns()
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        qapp.processEvents()
        frame = viewport.grab()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert not frame.isNull() and expected == edit.toPlainText() == doc.toPlainText()
        assert edit.textCursor().atEnd() and edit.cursorRect().intersects(viewport.rect())
        # 上一份排版完成后再翻页，避免把后台补排误计为共享段落的复用收益。
        qtbot.waitUntil(lambda: doc.begin().isVisible(), timeout=8000)
    print(f"5000 行草稿至文末首帧，首次 {samples[0]:.2f} ms，中段变更中位 {median(samples[1:]):.2f} ms")


@pytest.mark.parametrize("per_provider", [160, 1500])
def test_model_catalog_reselection(qtbot, per_provider):
    from plugins.conversation_engine.registries.provider_registry import ProviderRegistry
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

    Settings.get_instance()
    ProviderRegistry.get_instance().ensure_loaded()
    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    providers = [(f"本地 {i}", [f"demo-model-{j:04}" for j in range(per_provider)], i == 2) for i in range(4)]
    samples = []
    for index in range(18):
        start = thread_time_ns()
        picker.set_providers_data(providers, "本地 2", f"demo-model-{index:04}")
        samples.append((thread_time_ns() - start) / 1e6)
        assert len(picker._choices) == per_provider * 4
        assert picker._groups[2]["models"][index]["selected"]
    print(f"{per_provider * 4} 项模型目录重建，主线程 CPU 中位 {median(samples[2:]):.2f} ms")


def test_render_code_again_after_theme_switch(qapp):
    from plugins.qt_frontend.widgets.render.block_render import RenderCtx, _render_text_block

    texts = []
    for i in range(80):
        body = "".join(f"def score_{i}_{j}(x: int) -> int:\n    return x * {i + j} + 1\n" for j in range(7))
        texts.append("```python\n" + body + "```\n")
    samples = []
    for i in range(9):
        ctx = RenderCtx(pygments_style="dracula" if i % 2 == 0 else "friendly")
        start = thread_time_ns()
        rows = [_render_text_block(text, ctx, True, 0)[0] for text in texts]
        samples.append((thread_time_ns() - start) / 1e6)
        assert all("dfx-code-bar" in row and f"score_{j}_6" in row for j, row in enumerate(rows))
    print(f"80 个代码块交替主题重复渲染，主线程 CPU 中位 {median(samples[1:]):.2f} ms")
