"""非模态原生编辑器。拾取时只拦截一次点击，Escape 退出。"""

import json

from PyQt5 import sip
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QKeyEvent
from PyQt5.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class Editor(QDialog):
    def __init__(self, studio, scene):
        super().__init__(scene.desktop, Qt.WindowType.Tool)
        self.studio, self.scene = studio, scene
        self.setWindowTitle("界面工坊")
        self.setMinimumWidth(390)
        self.picking = False
        self.setObjectName("studioEditor")
        self.setStyleSheet("""
            QDialog#studioEditor {background:#f5f8fa;}
            QDialog#studioEditor QLabel {color:#36445a; background:transparent;}
            QDialog#studioEditor QPushButton, QDialog#studioEditor QComboBox, QDialog#studioEditor QLineEdit,
            QDialog#studioEditor QPlainTextEdit {background:white;color:#1c3143;border:1px solid #d6e0e6;
                padding:6px 9px;border-radius:7px;}
            QDialog#studioEditor QPushButton:hover {background:#e5f2ef;border-color:#509f91;}
            QDialog#studioEditor QPushButton#accent {background:#09695e;color:white;border:1px solid #09695e;}
            QDialog#studioEditor QPushButton#accent:hover {background:#138674;}
            QDialog#studioEditor QLabel#heading {font-size:20px; font-weight:700;color:#162a3d;}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        def row():
            line = QHBoxLayout()
            layout.addLayout(line)
            return line

        def button(line, label, action, main=False):
            widget = QPushButton(label)
            widget.setAutoDefault(False)
            if main:
                widget.setObjectName("accent")
            widget.clicked.connect(lambda: self.run(action))
            line.addWidget(widget)
            return widget

        bar = row()
        heading = QLabel("界面工坊")
        heading.setObjectName("heading")
        bar.addWidget(heading, 1)
        button(bar, "拾取控件", self.pick, True)
        bar = row()
        self.target = QComboBox()
        self.target.setEditable(True)
        self.target.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.target.setMinimumContentsLength(12)
        self.target.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        bar.addWidget(self.target, 1)
        button(bar, "上一级", self.parent_target)
        bar = row()
        self.kind = QComboBox()
        self.place = QComboBox()
        for label, value in [
            ("放入", "inside"),
            ("之前", "before"),
            ("之后", "after"),
            ("浮在上方", "float"),
            ("铺满区域", "cover"),
        ]:
            self.place.addItem(label, value)
        bar.addWidget(self.kind, 1)
        bar.addWidget(self.place, 1)
        self.text = QLineEdit()
        self.text.setPlaceholderText("标签文字")
        bar.addWidget(self.text, 1)
        button(bar, "添加", self.add)
        bar = row()
        button(bar, "隐藏", lambda: self.apply_style({"hidden": True}))
        button(bar, "横排", lambda: self.apply_style({"direction": "row"}))
        button(bar, "竖排", lambda: self.apply_style({"direction": "column"}))
        button(bar, "移到这里", self.move_selected)
        self.origin = QLineEdit()
        self.origin.setPlaceholderText("要移动的控件 ID")
        bar.addWidget(self.origin, 1)
        bar = row()
        bar.addWidget(QLabel("批量编辑 · JSON"), 1)
        button(bar, "示例", self.example)
        button(bar, "查看当前方案", self.plan)
        self.code = QPlainTextEdit()
        self.code.setMinimumHeight(116)
        layout.addWidget(self.code)
        self.example()
        bar = row()
        button(bar, "应用", lambda: self.scene.apply(json.loads(self.code.toPlainText())), True)
        button(bar, "撤销", scene.undo)
        button(bar, "重做", scene.redo)
        button(bar, "恢复默认", scene.clear)
        button(bar, "保存布局", studio.save)
        self.status = QLabel("铺满时按 Ctrl+Alt+0 恢复默认。保存后下次启动自动应用。")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def example(self):
        self.code.setPlainText(
            json.dumps(
                [
                    {
                        "op": "add",
                        "kind": "label",
                        "target": "desktop",
                        "id": "badge",
                        "place": "float",
                        "x": 40,
                        "y": 120,
                        "options": {"text": "我的空间"},
                        "style": {"background": "#145b62", "color": "#ffffff", "padding": 8, "radius": 6},
                    }
                ],
                ensure_ascii=False,
                indent=2,
            )
        )

    def plan(self):
        self.code.setPlainText(
            json.dumps([s for group in self.scene.plan() for s in group], ensure_ascii=False, indent=2)
        )

    def refresh(self):
        self.nodes = self.scene.nodes()
        selected = self.target.currentText()
        self.target.clear()
        self.target.addItems(self.nodes.keys())
        if selected in self.nodes:
            self.target.setCurrentText(selected)
        kind = self.kind.currentData()
        self.kind.clear()
        for label, key in [("标签", "label"), ("横排容器", "row"), ("竖排容器", "column"), ("聚焦输入框", "button")]:
            self.kind.addItem(label, key)
        for key in self.scene.registry.list_ui_module_ids():
            if key.startswith("studio."):
                self.kind.addItem(key[7:], key)
        if self.kind.findData(kind) >= 0:
            self.kind.setCurrentIndex(self.kind.findData(kind))

    def parent_target(self):
        parent = self.nodes[self.target.currentText()].parentWidget()
        self.target.setCurrentText(next((k for k, w in self.nodes.items() if w is parent), "desktop"))

    def move_selected(self):
        self.scene.apply(
            [dict(op="move", id=self.origin.text(), target=self.target.currentText(), place=self.place.currentData())]
        )

    def add(self):
        key = next(f"item{i}" for i in range(1, 130) if f"item{i}" not in self.nodes)
        kind = self.kind.currentData()
        options = {}
        if kind in {"label", "button"}:
            options["text"] = self.text.text() or ("写消息" if kind == "button" else "新标签")
        if kind == "button":
            options["focus"] = next((k for k, w in self.nodes.items() if type(w).__name__ == "SendableTextEdit"), "")
        self.scene.apply(
            [
                dict(
                    op="add",
                    id=key,
                    kind=kind,
                    options=options,
                    target=self.target.currentText(),
                    place=self.place.currentData(),
                )
            ]
        )

    def apply_style(self, attrs):
        self.scene.apply([dict(op="style", target=self.target.currentText(), style=attrs)])

    def run(self, action):
        try:
            action()
            self.refresh()
            if not self.picking:
                self.status.setText(
                    self.scene.error
                    or (
                        "已保存布局"
                        if action == self.studio.save
                        else f"已应用 {len(self.scene.batches)} 组修改 · 保存后下次启动自动应用"
                    )
                )
        except Exception as exc:
            self.status.setText(f"未完成 · {exc}")

    def pick(self):
        self.picking = True
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self.status.setText("单击主窗口里的控件，按 Esc 取消")

    def end_pick(self):
        self.picking = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

    def eventFilter(self, a0, a1):
        obj, event = a0, a1
        if self.picking and event is not None:
            if isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.end_pick()
                self.status.setText("已取消拾取")
                return True
            if (
                event.type() == QEvent.Type.MouseButtonPress
                and isinstance(obj, QWidget)
                and obj.window() is self.scene.desktop
                and not sip.isdeleted(obj)
            ):
                self.end_pick()
                self.refresh()
                while obj is not None:
                    key = next((k for k, w in self.nodes.items() if w is obj), None)
                    if key is not None:
                        self.target.setCurrentText(key)
                        self.status.setText(f"{key} · {type(obj).__name__} · {obj.width()} × {obj.height()}")
                        return True
                    obj = obj.parentWidget()
                return True
        return False

    def hideEvent(self, a0):
        event = a0
        if self.picking:
            self.end_pick()
        super().hideEvent(event)
