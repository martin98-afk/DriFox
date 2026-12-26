"""专注计时。根据实际经过的时间计算剩余秒数，避免切换窗口时累积漂移。"""

from math import ceil
from time import monotonic

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QPushButton

from .base import Tool


class Page(Tool):
    def __init__(self, name, title, accent, parent=None):
        super().__init__(title, accent, parent)
        self.rounds = 0
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self._tick)
        self.clock = QLabel(self)
        self.clock.setObjectName("clock")
        self.clock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.box.addWidget(self.clock)
        preset = QHBoxLayout()
        self.lengths = []
        for seconds, label in [(5, "体验 5 秒"), (900, "15 分"), (1500, "25 分")]:
            button = QPushButton(label, self)
            button.clicked.connect(lambda _, s=seconds: self._reset(s))
            preset.addWidget(button)
            self.lengths.append(button)
        self.box.addLayout(preset)
        self.action = QPushButton("开始", self)
        self.action.setObjectName("primary")
        self.action.clicked.connect(self._toggle)
        self.reset = QPushButton("重置", self)
        self.reset.clicked.connect(lambda: self._reset(self.duration))
        self.box.addWidget(self.action)
        self.box.addWidget(self.reset)
        self.box.addStretch(1)
        self._reset(1500)

    def _reset(self, seconds):
        self.timer.stop()
        self.duration = self.remaining = seconds
        self.status.setText("准备专注")
        self.action.setText("开始")
        self._paint_time()

    def _paint_time(self):
        m, s = divmod(ceil(self.remaining), 60)
        self.clock.setText(f"{m:02d}:{s:02d}")
        for button in self.lengths:
            button.setEnabled(not self.timer.isActive())

    def _toggle(self):
        if self.timer.isActive():
            self._tick()
            if self.remaining:
                self.timer.stop()
                self.action.setText("继续")
                self.status.setText("已暂停")
        else:
            self.remaining = self.remaining or self.duration
            self.end = monotonic() + self.remaining
            self.timer.start()
            self.action.setText("暂停")
            self.status.setText("专注中")
        self._paint_time()

    def _tick(self):
        self.remaining = max(0, self.end - monotonic())
        if not self.remaining:
            self.timer.stop()
            self.rounds += 1
            self.action.setText("再来一轮")
            self.status.setText(f"★ 完成第 {self.rounds} 轮，休息一下吧")
        self._paint_time()
