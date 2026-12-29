"""按稳定 ID 复用原生控件。协议只接受数据，不能指定类、属性名或调用宿主函数。"""

from PyQt5.QtCore import QSignalBlocker, Qt
from PyQt5.QtWidgets import QCheckBox, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox

_TYPES = {
    "input": QLineEdit,
    "label": QLabel,
    "textarea": QPlainTextEdit,
    "number": QSpinBox,
    "checkbox": QCheckBox,
    "button": QPushButton,
}


def check_values(rows, state):
    for row in rows:
        for field in ("visible", "enabled"):
            if field in row and type(state.get(row[field])) is not bool:
                raise ValueError("条件绑定需要布尔值")
        if "bind" not in row:
            continue
        required = {"checkbox": bool, "number": int}.get(row["type"], str)
        value = state.get(row["bind"])
        if type(value) is not required or (required is int and abs(value) > 2147483647):
            raise ValueError("控件绑定值缺失或类型错误")


def _new(card, row, session):
    name, kind = row["id"], row["type"]
    widget = _TYPES[kind](card)
    widget.setObjectName(name)

    def send(event, *args):
        current = session.rows.get(name)
        if current is None or card.widgets.get(name) is not widget:
            return
        patch = {current["bind"]: args[0]} if event == "change" else {}
        session.send_event(name, event, patch)

    if kind == "label":
        widget.setTextFormat(Qt.TextFormat.PlainText)
        widget.setWordWrap(True)
        widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    elif kind == "input":
        widget.setMaxLength(16384)
        widget.textChanged.connect(lambda value: send("change", value))
        widget.returnPressed.connect(lambda: send("submit"))
    elif kind == "textarea":
        widget.textChanged.connect(lambda: send("change", widget.toPlainText()))
    elif kind == "checkbox":
        widget.toggled.connect(lambda checked: send("change", checked))
    elif kind == "number":
        widget.setRange(-2147483647, 2147483647)
        widget.valueChanged.connect(lambda value: send("change", value))
    else:
        widget.clicked.connect(lambda: send("click"))
    return widget


def _update(widget, row, state):
    kind = row["type"]
    label = row.get("text", "")
    value = state.get(row.get("bind"), label)
    with QSignalBlocker(widget):
        widget.setEnabled(state.get(row.get("enabled"), True))
        widget.setVisible(state.get(row.get("visible"), True))
        if kind in ("input", "textarea"):
            widget.setPlaceholderText(row.get("placeholder", ""))
            widget.setAccessibleName(label or row["id"])
        if kind == "checkbox":
            widget.setText(label)
            widget.setChecked(value)
        elif kind == "number":
            widget.setValue(value)
        elif kind == "textarea":
            if widget.toPlainText() != value:
                widget.setPlainText(value)
        elif widget.text() != value:
            widget.setText(value)


def render(card, session, rows, state, changed, *, mount):
    check_values(rows.values(), state)
    if mount:
        previous = card.widgets
        widgets = {}
        for name, row in rows.items():
            w = previous.get(name)
            if w is None or session.rows[name]["type"] != row["type"]:
                w = _new(card, row, session)
            widgets[name] = w
        layout = card.layout()
        for name, w in previous.items():
            if w is not widgets.get(name):
                layout.removeWidget(w)
                w.hide()
                w.deleteLater()
        for i, w in enumerate(widgets.values()):
            if layout.indexOf(w) != i:
                layout.insertWidget(i, w)
        card.widgets = widgets
    for name, row in rows.items():
        if mount or any(row.get(field) in changed for field in ("bind", "enabled", "visible")):
            _update(card.widgets[name], row, state)
