"""同一构造方法影响多张卡片。只测刷新和提交，不计入建窗及语法解析。"""

import ast
import sys
from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtWidgets import QLabel, QWidget

from drifox_zero.live_instances import instance_plan
from drifox_zero.loaders.live_source import Change, ReloadTransaction
from plugins.qt_frontend import live_ui

pytestmark = pytest.mark.perf


def _constructor(title, size):
    body = "".join(f"    self.field{i} = {i}\n" for i in range(size))
    return ast.parse(f"def __init__(self):\n{body}    self.setToolTip({title!r})").body[0]


def test_constructor_plan():
    before, after = _constructor("old", 500), _constructor("new", 501)
    change = Change(sys.modules[__name__], QWidget, "__init__", before, after)
    samples = []
    for _ in range(17):
        start = perf_counter_ns()
        defaults, changed, required = instance_plan([change])
        samples.append((perf_counter_ns() - start) / 1e6)
        assert set(defaults) == {"field500"} and changed == {"__init__"} and not required
    print(f"plan 500 fields median_ms={median(samples[2:]):.3f}")


@pytest.mark.parametrize("kind", ["constructor", "refresh"])
def test_many_instances(qtbot, kind):
    class Card(QLabel):
        pass

    if kind == "refresh":

        def refresh_live(self, *, undo):
            self.setToolTip(version)

        Card.refresh_live = refresh_live

    owner = QWidget()
    qtbot.addWidget(owner)
    cards = [Card(str(i), owner) for i in range(200)]
    for card in cards:
        card.setToolTip("0")
    samples = []
    for n in range(1, 13):
        version = str(n)
        if kind == "constructor":
            change = Change(
                sys.modules[__name__], Card, "__init__", _constructor(str(n - 1), 32), _constructor(version, 32)
            )
        else:
            change = Change(sys.modules[__name__], Card, "refresh_live", None, None)
        start = perf_counter_ns()
        with ReloadTransaction() as undo:
            live_ui.refresh([change], undo)
            undo.commit()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert all(w.toolTip() == version and w.text() == str(i) for i, w in enumerate(cards))
    print(f"{kind} x 200 median_ms={median(samples[2:]):.3f}")


def test_method_plan():
    body = "".join(f"    self.render(self.field{i})\n" for i in range(500))
    method = ast.parse("def render_all(self):\n" + body).body[0]
    change = Change(sys.modules[__name__], QWidget, "render_all", None, method)
    samples = []
    for _ in range(17):
        start = perf_counter_ns()
        plan = instance_plan([change])
        samples.append((perf_counter_ns() - start) / 1e6)
        assert plan == ({}, {"render_all"}, {})
    print(f"plan method 500 reads median_ms={median(samples[2:]):.6f}")
