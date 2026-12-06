# -*- coding: utf-8 -*-
"""A small, self-contained custom list mounted in the conversation-list area."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import isDarkTheme

_SAMPLE_NOTES = (
    ("Product planning", "Today · 10:30", "Roadmap, release scope, and owners"),
    ("Design review", "Yesterday · 15:00", "Feedback on the settings redesign"),
    ("Weekly sync", "Dec 2 · 09:30", "Progress updates and next steps"),
)


class MeetingNotesList(QWidget):
    """Example meeting list with selectable rows and an empty create action."""

    def __init__(self, parent: QWidget | None = None, context: dict[str, Any] | None = None):
        super().__init__(parent)
        self.context = context or {}
        self._rows: list[QPushButton] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self._heading = QLabel("Meeting Notes", self)
        self._heading.setObjectName("meetingNotesHeading")
        layout.addWidget(self._heading)

        self._create_button = QPushButton("＋  New note", self)
        self._create_button.setCursor(Qt.PointingHandCursor)
        self._create_button.clicked.connect(self._create_note)
        layout.addWidget(self._create_button)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._content = QWidget(self._scroll)
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 2, 0, 2)
        self._content_layout.setSpacing(4)
        for title, date, summary in _SAMPLE_NOTES:
            self._add_note_row(title, date, summary)
        self._content_layout.addStretch(1)
        self._scroll.setWidget(self._content)
        layout.addWidget(self._scroll, 1)

        self._status = QLabel("Select a note to open it.", self)
        self._status.setObjectName("meetingNotesStatus")
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        self.refresh_style()

    def _add_note_row(self, title: str, date: str, summary: str) -> None:
        button = QPushButton(f"{title}\n{date}\n{summary}", self._content)
        button.setObjectName("meetingNoteRow")
        button.setCursor(Qt.PointingHandCursor)
        button.setMinimumHeight(68)
        button.setToolTip(f"{title} · {date}")
        button.setProperty("fullText", button.text())
        button.clicked.connect(lambda _checked=False, note=title: self._select_note(note))
        self._content_layout.addWidget(button)
        self._rows.append(button)

    def set_compact(self, compact: bool) -> None:
        for widget in (self._heading, self._create_button, self._status):
            widget.setVisible(not compact)
        margin = 2 if compact else 8
        self.layout().setContentsMargins(margin, margin, margin, margin)
        for row in self._rows:
            full_text = row.property("fullText")
            row.setText(full_text[:1] if compact else full_text)
            row.setMinimumHeight(32 if compact else 68)

    def _select_note(self, title: str) -> None:
        self._status.setText(f"Selected: {title}")

    def _create_note(self) -> None:
        self._status.setText("Connect this action to your note editor.")

    def refresh_style(self) -> None:
        """Refresh the example's colors when the host theme changes."""
        dark = isDarkTheme()
        text = "#f2f2f2" if dark else "#252525"
        muted = "#a8a8a8" if dark else "#686868"
        background = "#252525" if dark else "#ffffff"
        hover = "#343434" if dark else "#f1f4f8"
        border = "#414141" if dark else "#e1e5eb"
        self.setStyleSheet(
            f"""
            QWidget {{ color: {text}; background: transparent; }}
            QLabel#meetingNotesHeading {{ font-size: 15px; font-weight: 600; }}
            QLabel#meetingNotesStatus {{ color: {muted}; font-size: 11px; }}
            QPushButton {{
                color: {text}; background: {background}; border: 1px solid {border};
                border-radius: 6px; padding: 7px; text-align: left;
            }}
            QPushButton:hover {{ background: {hover}; }}
            QPushButton#meetingNoteRow {{ font-size: 11px; }}
            """
        )
