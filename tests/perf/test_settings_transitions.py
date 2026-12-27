"""动态设置卡操作成本，记录首次点击、布局落稳和重新折叠。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from plugins.qt_frontend.qt import ExpandSettingCard
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.settings.expand_height_mixin import DynamicHeightExpandCardMixin

pytestmark = pytest.mark.perf


class _SettingsList(DynamicHeightExpandCardMixin, ExpandSettingCard):
    pass


def test_settings_card_toggle_cost(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(640, 620)
    layout = QVBoxLayout(host)
    card = _SettingsList(None, "插件组件", "按插件管理可用组件")
    layout.addWidget(card)
    layout.addStretch()
    for i in range(120):
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.addWidget(QLabel(f"组件 {i}"))
        row_layout.addWidget(QLabel("已启用"))
        card.viewLayout.addWidget(row)
    host.show()
    qapp.processEvents()

    samples = {"展开": [], "收起": [], "展开落定": []}
    for _ in range(14):
        for expand in (True, False):
            start = perf_counter()
            card.card.expandButton.click()
            elapsed = (perf_counter() - start) * 1000
            samples["展开" if expand else "收起"].append(elapsed)
            animation = card._expand_height_ani
            animation.setCurrentTime(animation.duration() // 2)
            qapp.processEvents()
            start = perf_counter()
            animation.setCurrentTime(animation.duration())
            qapp.processEvents()
            if expand:
                samples["展开落定"].append((perf_counter() - start) * 1000)
            assert card.view.isHidden() != expand
            assert card.height() == card.card.height() + (card.viewLayout.sizeHint().height() if expand else 0)

    for name, times in samples.items():
        print(f"设置卡{name} 中位 {median(times[2:]):.3f} ms  最大 {max(times[2:]):.3f} ms")
