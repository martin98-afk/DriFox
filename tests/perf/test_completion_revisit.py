"""补全退格改词、命令模型候选跨屏逐项导航，包含同步确认前的剩余工作和组件绘制。"""

from itertools import cycle

import pytest
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.conversation_engine.core.commands.command_manager import CommandParameter
from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


def test_revisit_large_file_query(qapp, qtbot, tmp_path, monkeypatch):
    card = FileMentionCard()
    qtbot.addWidget(card)
    card.resize(640, 380)
    root = str(tmp_path)
    # 合成清单与物理目录无关，避免监视器刷新覆盖本次样本。
    monkeypatch.setattr(card, "_update_fs_watcher", lambda: None)
    card.set_root_dir(root)
    card._cache_dirty = False
    card._file_cache = [
        dict(type="file", name=f"model_{i:05}.py", path=f"/src/{i}", relative_path=f"项目/src/model_{i:05}.py")
        for i in range(100000)
    ]
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    monkeypatch.setattr(card, "_collect_session_items", lambda: [])

    def search(query, expected):
        card.show_card(root, query)
        card._flush_pending_filter()
        assert len(card._filtered_items) == expected + 1
        assert not card.grab().isNull()

    def revise():
        search("model_999", 856)
        search("model_99", 8146)
        search("model_998", 856)
        search("model_99", 8146)

    search("model_99", 8146)
    _sample("10 万文件重复退格改词 4 键含抓图", revise, qapp, rounds=12)

    # 前进时的查询每轮更换，只有退格回到同一前缀时命中缓存。
    digits = cycle("0123456789")

    def change_suffix():
        for _ in range(2):
            search("model_9" + next(digits), 8146)
            search("model_9", 40951)

    search("model_9", 40951)
    _sample("10 万文件逐次换词 4 键含抓图", change_suffix, qapp, rounds=12)


def test_model_option_scroll(qapp, qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(540, 420)
    card = CommandCard()
    QVBoxLayout(host).addWidget(card)
    host.show()
    card._data_provider = {"model_options": [f"本地模型/model-{i:04d}" for i in range(1500)]}
    card._detail_mode = card._detail_has_params = True
    card._detail_cmd_name = "test"
    card._build_param_widgets([CommandParameter(name="--model=", description="选择模型", param_type="value")])
    card._scroll_area.hide()
    card._detail_container.show()
    card.show()
    card._switch_to_value_selection(card._param_widgets[0])
    qapp.processEvents()

    def navigate():
        for _ in range(24):
            card.select_next()
        assert card._selected_value_entry()[0] == "本地模型/model-0024"
        assert not card.grab().isNull()
        for _ in range(24):
            card.select_prev()
        assert card._selected_value_entry()[0] == "本地模型/model-0000"
        assert not card.grab().isNull()

    _sample("1500 个模型往返 48 行含两次抓图", navigate, qapp, rounds=25)
