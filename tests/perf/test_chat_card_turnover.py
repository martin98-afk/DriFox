"""消息滚动回收和切换会话时，分别测量同步部分与延迟删除完成的时间。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.ui_helpers import delete_widgets_from_layout

pytestmark = pytest.mark.perf


def test_recycle_message_cards(qtbot, qapp):
    host = QWidget()
    qtbot.addWidget(host)
    host.setStyleSheet("QWidget { background: #333; }")
    layout = QVBoxLayout(host)
    host.resize(620, 800)
    host.show()
    sync, total = [], []
    for _ in range(13):
        cards = [MessageCard(role=role) for role in ("user", "assistant") * 6]
        for card in cards:
            layout.addWidget(card)
        qapp.processEvents()
        start = perf_counter()
        assert delete_widgets_from_layout(cards, layout) == len(cards)
        sync.append((perf_counter() - start) * 1000)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        total.append((perf_counter() - start) * 1000)
        assert not layout.count() and all(sip.isdeleted(card) for card in cards)
    print(f"回收 12 张消息卡，同步中位 {median(sync[1:]):.3f} ms，含延迟销毁中位 {median(total[1:]):.3f} ms")


def test_model_parameters_refresh(qtbot, qapp):
    from plugins.qt_frontend.widgets.cards.settings.model_config_card import ModelConfigCard

    card = ModelConfigCard()
    qtbot.addWidget(card)
    card.resize(540, 360)
    config = {"最大Token": 32768, "最大输出": 8192, "思考模式": True, "温度": 0.6, "top_p": 0.95}
    card.set_config("test", config)
    card.show()
    qapp.processEvents()
    for updated in (False, True):
        samples = []
        for i in range(24):
            if updated:
                config["温度"] = 0.6 if i % 2 else 1.2
            start = perf_counter()
            card.set_config("test", config)
            samples.append((perf_counter() - start) * 1000)
            qapp.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            assert card.get_config() == config
        print(f"参数卡刷新，修改温度={updated}，中位 {median(samples[4:]):.3f} ms")
