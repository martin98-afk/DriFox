"""把 Servo 表单请求呈现为异步 Qt 对话框。"""

import re

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QColorDialog,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QInputDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
)


def page_dialog(parent, event):
    """返回对话框及读取确认值的函数。取消和导航失效由调用者处理。"""
    kind = event["kind"]
    if kind == "file":
        dialog = QFileDialog(parent)
        dialog.setAcceptMode(QFileDialog.AcceptOpen)
        dialog.setFileMode(QFileDialog.ExistingFiles if event["multiple"] else QFileDialog.ExistingFile)
        patterns = ["*." + ext for ext in event["filters"] if re.fullmatch(r"[\w.+-]+", ext)]
        if patterns:
            dialog.setNameFilters(["网页推荐类型 (" + " ".join(patterns) + ")", "所有文件 (*)"])
        read = dialog.selectedFiles
    elif kind == "color":
        rgb = event.get("color") or {"red": 0, "green": 0, "blue": 0}
        dialog = QColorDialog(QColor(rgb["red"], rgb["green"], rgb["blue"]), parent)

        def read():
            color = dialog.currentColor()
            return {"red": color.red(), "green": color.green(), "blue": color.blue()}

    elif kind == "select":
        dialog = QDialog(parent)
        layout = QVBoxLayout(dialog)
        choices = QListWidget(dialog)
        choices.setSelectionMode(
            QAbstractItemView.MultiSelection if event["multiple"] else QAbstractItemView.SingleSelection
        )
        layout.addWidget(choices)
        selected = set(event["selected"])
        for entry in event["options"]:
            group = entry.get("Optgroup")
            if group and group["label"]:
                heading = QListWidgetItem(group["label"], choices)
                heading.setFlags(Qt.NoItemFlags)
            for option in group["options"] if group else [entry["Option"]]:
                item = QListWidgetItem(option["label"], choices)
                item.setData(Qt.UserRole, option["id"])
                if option["is_disabled"]:
                    item.setFlags(Qt.NoItemFlags)
                item.setSelected(option["id"] in selected)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, parent=dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def read():
            return [item.data(Qt.UserRole) for item in choices.selectedItems()]

    elif kind == "auth":
        dialog = QDialog(parent)
        form = QFormLayout(dialog)
        realm = QLabel(("代理认证，目标站点 " if event["proxy"] else "站点认证 ") + event["origin"])
        realm.setTextFormat(Qt.PlainText)
        form.addRow(realm)
        user = QLineEdit()
        password = QLineEdit()
        password.setEchoMode(QLineEdit.Password)
        form.addRow("用户名", user)
        form.addRow("密码", password)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)

        def read():
            return {"user": user.text(), "password": password.text()}

    elif kind == "prompt":
        dialog = QInputDialog(parent)
        dialog.setLabelText(event["text"])
        for label in dialog.findChildren(QLabel):
            label.setTextFormat(Qt.PlainText)
        dialog.setTextValue(event["value"])
        read = dialog.textValue
    else:
        dialog = QMessageBox(parent)
        dialog.setTextFormat(Qt.PlainText)
        if kind == "permission":
            dialog.setText("当前标签内的网页内容请求权限 " + event["feature"] + "。允许此次请求？")
        else:
            dialog.setText(event["text"])
        dialog.setStandardButtons(QMessageBox.Ok if kind == "alert" else QMessageBox.Ok | QMessageBox.Cancel)
        dialog.setDefaultButton(QMessageBox.Ok if kind == "alert" else QMessageBox.Cancel)

        def read():
            return dialog.standardButton(dialog.clickedButton()) == QMessageBox.Ok

    titles = {
        "file": "网页选择文件",
        "color": "网页选择颜色",
        "select": "网页选项",
        "auth": "HTTP 身份验证",
        "permission": "网页权限",
        "prompt": "网页输入",
        "confirm": "网页确认",
        "alert": "网页消息",
    }
    dialog.setWindowTitle(titles[kind])
    return dialog, read
