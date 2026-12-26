"""预览底部的普通意见和多处标注共用一次发送。"""

from __future__ import annotations

import json

from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLineEdit, QPushButton

from .markers import Marker, Note
from .trial_icons import icon


class FeedbackBar(QFrame):
    def __init__(self, panel):
        super().__init__(panel)
        self.setObjectName("feedback")
        self.panel = panel
        self.overlay = None
        self.notes: list[Note] = []
        self.dark = False
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 6, 6, 6)
        row.setSpacing(6)
        self.pin = QPushButton("标注")
        self.pin.setCheckable(True)
        self.pin.clicked.connect(self.toggle)
        self.input = QLineEdit()
        self.input.setMinimumWidth(30)
        self.input.setMaxLength(2000)
        self.input.setAccessibleName("整体修改意见")
        self.input.returnPressed.connect(self.submit)
        self.input.textChanged.connect(self.sync)
        self.send = QPushButton()
        self.send.setObjectName("send")
        self.send.clicked.connect(self.submit)
        self.send.setFixedSize(31, 31)
        row.addWidget(self.pin)
        row.addWidget(self.input, 1)
        row.addWidget(self.send)
        self.sync()
        self.hide()

    def style_bar(self, text, accent, dark):
        self.dark = dark
        bg, line = ("#292e39", "#454d60") if dark else ("#ffffff", "#d6dfea")
        self.setStyleSheet(
            f"QFrame#feedback {{background:{bg};border:1px solid {line};border-radius:14px;}}"
            f"QLineEdit,QPushButton {{font-size:13px;border-radius:8px;color:{text};"
            "background:transparent;border:0;padding:5px 2px;}"
            f"QPushButton {{color:{accent};font-weight:500;padding:6px 8px;background:rgba(78,133,250,24);}}"
            "QPushButton:hover,QPushButton:focus {background:rgba(78,133,250,45);}"
            "QPushButton:checked {background:#2563eb;color:white;}"
            "QPushButton#send {color:white;background:#2563eb;border-radius:10px;padding:0;}"
            "QPushButton#send:hover {background:#174dcb;}"
            "QPushButton#send:disabled {background:rgba(128,148,182,40);}"
        )
        icon(self.send, "send", "发送修改意见 · 回车", "white", 18)
        if self.overlay:
            self.overlay.editor.style_editor(dark)
        self._pin_icon()

    def _pin_icon(self):
        if self.overlay:
            icon(self.pin, "check", "结束标注，保留意见并继续试用 · Esc", "white", 16)
        else:
            icon(self.pin, "mark", "点选元素，拖动框选，按住 Alt 指定位置", "#9abaff" if self.dark else "#265bca", 16)

    def sync(self):
        active = self.overlay
        count = len(self.notes)
        ready = bool(self.input.text().strip() or count)
        if active and active.editing >= 0:
            written = bool(active.editor.input.text().strip())
            active.editor.save.setEnabled(written)
            if not written and not self.notes[active.editing].text:
                count -= 1
                ready = bool(count or self.input.text().strip())
        self.pin.setText("完成" if active else "标注")
        self.send.setText(f"发送 {count}" if count else "")
        self.send.setFixedWidth(76 if count else 31)
        hint = "补充意见…" if count else "点选元素或框选" if active else "想怎么改？"
        self.input.setPlaceholderText(hint)
        self.send.setEnabled(ready and not (active and active.pending))
        label = f"一起发送 {count} 处标注" if count else "发送修改意见 · 回车"
        self.send.setToolTip(label)
        self.send.setAccessibleName(label)

    def snapshot(self):
        notes = self.notes.copy()
        layer = self.overlay
        if layer and layer.editing >= 0:
            i = layer.editing
            note = notes[i]
            text = layer.editor.input.text().strip() or note.text
            if not text and len(notes) > 1:
                notes.pop(i)
            else:
                notes[i] = Note(note.target, text)
        return self.input.text(), notes

    def restore(self, snapshot):
        text, notes = snapshot
        if self.input.text() or self.notes:
            return
        self.input.setText(text)
        self.notes = notes.copy()
        self.sync()

    @property
    def annotation(self):
        _, notes = self.snapshot()
        return "\n".join(
            json.dumps({"编号": i, "用户意见": note.text, "元素定位": note.target.describe()}, ensure_ascii=False)
            for i, note in enumerate(notes, 1)
        )

    def clear(self):
        self.toggle(False)
        self.notes.clear()
        self.input.clear()
        self.sync()

    def toggle(self, active):
        if self.overlay is not None:
            self.overlay.finish()
            self.overlay.hide()
            self.overlay.deleteLater()
            self.overlay = None
        if active and self.panel.widget is not None:
            self.overlay = Marker(self, self.panel.widget)
            self.overlay.reposition()
        self.pin.setChecked(self.overlay is not None)
        self._pin_icon()
        self.sync()

    def submit(self):
        if not self.send.isEnabled():
            return
        value, notes = self.snapshot()
        brief = value.strip()
        if notes:
            comments = "\n".join(f"{i}. {n.text}" for i, n in enumerate(notes, 1) if n.text)
            summary = "\n".join(filter(None, (brief, comments)))
            brief = summary if len(summary) <= 2000 else brief or f"按附带的 {len(notes)} 处标注修改。"
        if brief and self.panel.send_feedback(brief, self.annotation):
            self.clear()
