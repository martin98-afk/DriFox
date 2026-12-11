"""当前网页的 DOM、控制台、网络请求与站点数据。"""

from PyQt5 import sip
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

_open_devtools = []


def open_devtools_for(owner):
    view = owner._current_view()
    if view is None:
        return
    window = QDialog(owner)
    window.setWindowFlag(Qt.Window)
    window.setAttribute(Qt.WA_DeleteOnClose)
    window.setWindowTitle("网页开发者工具 — " + view.title())
    window.resize(900, 650)
    layout = QVBoxLayout(window)
    tabs = QTabWidget(window)
    layout.addWidget(tabs)
    source = QPlainTextEdit()
    source.setReadOnly(True)
    tabs.addTab(source, "DOM")

    def refresh_dom(*_):
        view.page().toHtml(lambda html: source.setPlainText(html or "") if not sip.isdeleted(source) else None)

    view.loadFinished.connect(refresh_dom)
    view.destroyed.connect(window.close)
    if hasattr(view, "attachInspector"):
        console = QPlainTextEdit()
        console.setReadOnly(True)
        console.setMaximumBlockCount(2000)
        network = QPlainTextEdit()
        network.setReadOnly(True)
        network.setMaximumBlockCount(2000)
        tabs.addTab(console, "控制台")
        tabs.addTab(network, "网络请求")

        def diagnostic(level, text):
            if level == "network":
                network.appendPlainText(text)
            else:
                console.appendPlainText(f"[{level}] {text}")

        view.diagnosticMessage.connect(diagnostic)
        view.attachInspector()
        storage = QWidget()
        box = QVBoxLayout(storage)
        sites = QListWidget()
        box.addWidget(sites)
        buttons = QHBoxLayout()
        box.addLayout(buttons)
        refresh = QPushButton("刷新")
        remove = QPushButton("清除此站点数据")
        buttons.addWidget(refresh)
        buttons.addWidget(remove)
        tabs.addTab(storage, "站点数据")

        def update_sites(entries):
            if sip.isdeleted(sites):
                return
            sites.clear()
            for entry in entries or []:
                types = [name for name in ("cookies", "local", "session") if entry[name]]
                item = QListWidgetItem(entry["name"] + "  (" + ", ".join(types) + ")", sites)
                item.setData(Qt.UserRole, entry["name"])

        def refresh_sites(*_):
            view.page().siteData(update_sites)

        def remove_selected():
            if item := sites.currentItem():
                site = item.data(Qt.UserRole)
                if (
                    QMessageBox.question(
                        window,
                        "清除站点数据",
                        f"清除 {site} 的 Cookie 和网页存储？",
                        QMessageBox.Yes | QMessageBox.No,
                        QMessageBox.No,
                    )
                    == QMessageBox.Yes
                ):
                    view.page().clearSiteData(site, refresh_sites)

        refresh.clicked.connect(refresh_sites)
        remove.clicked.connect(remove_selected)
        tabs.currentChanged.connect(lambda _: refresh_sites() if tabs.currentWidget() is storage else None)

    def cleanup(*_):
        if window in _open_devtools:
            _open_devtools.remove(window)
        if not sip.isdeleted(view):
            view.loadFinished.disconnect(refresh_dom)
            if hasattr(view, "attachInspector"):
                view.diagnosticMessage.disconnect(diagnostic)
                view.detachInspector()

    window.destroyed.connect(cleanup)
    _open_devtools.append(window)
    window.show()
    refresh_dom()
