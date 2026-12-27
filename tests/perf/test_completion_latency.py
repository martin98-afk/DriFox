"""离屏交互计时，导航包含布局和视口截图，不等待动画结束。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtWidgets import QScrollArea, QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard
from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

pytestmark = pytest.mark.perf


def _sample(qapp, name, action, repeat=20):
    samples = []
    for _ in range(repeat + 2):
        qapp.processEvents()
        start = perf_counter_ns()
        action()
        samples.append((perf_counter_ns() - start) / 1e6)
    times = sorted(samples[2:])
    print(f"{name} P50 {median(times):.3f} ms  P95 {times[round((repeat - 1) * 0.95)]:.3f} ms")


def _files(qtbot, count):
    card = FileMentionCard()
    qtbot.addWidget(card)
    card._file_cache = [
        dict(name=f"module_{n:05}.py", path=f"/src/{n}", relative_path=f"src/module_{n:05}.py", type="file")
        for n in range(count)
    ]
    card._collect_session_items = lambda: []
    card._collect_mention_items = lambda: []
    card.resize(620, 420)
    card.load_items("module")
    card._filter_timer.stop()
    card._do_filter_and_render()
    card.show()
    return card


def test_file_end(qapp, qtbot):
    card = _files(qtbot, 1500)
    qapp.processEvents()
    start = perf_counter_ns()
    card.select_edge(False)
    card._scroll_layout.activate()
    card.grab()
    print(f"1500 文件首次 End {(perf_counter_ns() - start) / 1e6:.2f} ms  行数 {len(card._item_widgets)}")
    assert card._selected_index == 1500


def test_file_filter(qapp, qtbot):
    card = _files(qtbot, 30000)
    for query in ("mo", "mdl", "module&23|41"):
        _sample(qapp, f"30000 文件筛选 {query}", lambda: card.load_items(query), 10)
        assert len(card._filtered_items) > 1


def test_typing_file_path(qapp, qtbot):
    card = _files(qtbot, 30000)

    def type_sequence():
        for query in ("module_11", "module_112", "module_1122", "module_11223"):
            card.load_items(query)
        assert [item["name"] for item in card._filtered_items if item["type"] == "file"] == ["module_11223.py"]

    _sample(qapp, "30000 文件逐键收窄 4 键合计", type_sequence, 12)


@pytest.mark.parametrize("kind", ["file", "command"])
def test_completion_navigation(qapp, qtbot, kind):
    if kind == "file":
        card = _files(qtbot, 80)
    else:
        card = CommandCard()
        qtbot.addWidget(card)
        card.resize(620, 420)
        card._ui_cmds_version = UIPluginRegistry.get_instance().get_ui_commands_version()
        card._all_items_cache = [dict(name=f"cmd-{i}", type="command", description="切换到工具") for i in range(80)]
        card._cache_dirty = False
        card.show_card("")
    qapp.processEvents()
    assert len(card._filtered_items) >= 80

    def navigate():
        for _ in range(8):
            card.select_next()
        for _ in range(8):
            card.select_prev()
        card.grab()

    _sample(qapp, f"{kind} 连续选中 16 次", navigate)


def test_model_list_refresh(qapp, qtbot):
    area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(950, 640)
    editor = ModelListEditorWidget([f"model-{i}" for i in range(240)])
    area.setWidget(editor)
    area.show()
    while editor._pending_rows:
        editor._build_rows_batch()
    qapp.processEvents()

    def refresh():
        editor.refresh_style()
        area.grab()

    _sample(qapp, "240 个模型刷新", refresh, 6)
    _sample(qapp, "240 个模型过滤", lambda: (editor.searchEdit.setText("23"), editor.searchEdit.clear()), 10)
    print(f"模型子控件 {len(editor.findChildren(QWidget))}")


def test_history_span_split(qapp, qtbot):
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout
    from tests.widgets.test_history_jump_chunked_load import _make_win

    area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(900, 600)
    win = _make_win()
    win.chat_container = QWidget()
    win.chat_layout = ChatMessageLayout(win.chat_container, area)
    area.setWidget(win.chat_container)
    area.show()
    layout = win.chat_layout
    pos = 0
    win._insert_history_span(0, 2048, 120, 0)
    qapp.processEvents()
    layout.activate()
    initial = layout.sizeHint().height()

    def split():
        nonlocal pos
        win._split_history_span(pos, win._batch_placeholders[pos], pos, pos + 12)
        pos += 12
        layout.activate()

    _sample(qapp, "历史连续拆分 12 行", split)
    assert layout.sizeHint().height() == initial


def test_stream_chart_scan(qapp):
    from types import SimpleNamespace
    from typing import cast

    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from benchmarks.bench_scene_fluency import _long_md

    viewer = SimpleNamespace(_stream_scan_applicable=lambda _: None, _svg_progress=lambda _: None)
    source = _long_md(96000)
    blocks = [{"type": "text", "text": ""}]

    def stream():
        for end in range(1200, len(source) + 1, 1200):
            blocks[0]["text"] = source[:end]
            result, _ = CodeWebViewer._v2_chart_blocks(cast(CodeWebViewer, viewer), blocks, 0)
            assert result[0]["text"] == blocks[0]["text"]

    _sample(qapp, "96000 字混排 80 包图表检查", stream, 6)


def test_command_value_filter(qapp, qtbot):
    from plugins.conversation_engine.core.commands.command_manager import CommandParameter

    card = CommandCard()
    qtbot.addWidget(card)
    card.resize(620, 420)
    card._data_provider = {"model_options": [f"model-{i:04d}" for i in range(1500)]}
    card._detail_mode = card._detail_has_params = True
    card._detail_cmd_name = "test"
    card._build_param_widgets([CommandParameter(name="--model=", description="选择模型", param_type="value")])
    card._scroll_area.hide()
    card._detail_container.show()
    card.show()
    qapp.processEvents()
    start = perf_counter_ns()
    card._switch_to_value_selection(card._param_widgets[0])
    card.grab()
    print(f"1500 枚举首次展开 {(perf_counter_ns() - start) / 1e6:.2f} ms  行数 {len(card._value_widgets)}")

    def refine():
        card._refresh_value_list("1499")
        assert card._value_widgets[0].value == "model-1499"
        card._refresh_value_list("")
        card.grab()

    _sample(qapp, "1500 枚举筛选再清空", refine, 5)
