# -*- coding: utf-8 -*-
"""工作台浏览器的 HTTP(S) 链接另存和下载记录。"""

import os
import webbrowser
from pathlib import Path

from PyQt5.QtCore import QIODevice, QSaveFile, QStandardPaths, Qt, QUrl
from PyQt5.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt5.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import FluentIcon

from app.plugins.sdk import Colors

from .data import AsyncDataLoader, clear_downloads, update_download_state, upsert_download
from .panel_base import _PanelMixin, apply_panel_theme, build_footer, build_header, show_singleton_panel
from .theme import font_css, theme_colors

# 状态色（design_tokens 常量，仅状态文字用，不作主题主色）
_STATE_COLORS = {
    "finished": Colors.SUCCESS,
    "cancelled": Colors.WARNING,
    "interrupted": Colors.ERROR,
}

def save_link(owner, address):
    url = QUrl(address)
    if not url.isValid() or url.scheme() not in {"http", "https"}:
        owner._set_status("只能另存 HTTP 或 HTTPS 链接")
        return
    directory = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
    filename = Path(url.fileName()).name or "download"
    target, _ = QFileDialog.getSaveFileName(owner, "链接另存为", str(Path(directory) / filename))
    if not target:
        return
    output = QSaveFile(target)
    if not output.open(QIODevice.WriteOnly):
        owner._set_status(output.errorString())
        return
    manager = getattr(owner, "_network_manager", None)
    if manager is None:
        manager = owner._network_manager = QNetworkAccessManager(owner)
    request = QNetworkRequest(url)
    request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.NoLessSafeRedirectPolicy)
    reply = manager.get(request)
    reply.setReadBufferSize(256 * 1024)
    download_id = upsert_download(address, target, "downloading", 0, -1)
    written = 0
    active = True

    def receive():
        nonlocal written
        data = reply.readAll()
        if output.write(data) != data.size():
            reply.abort()
            return
        written += data.size()

    def interrupted():
        if active:
            output.cancelWriting()
            update_download_state(download_id, "interrupted", written, -1)

    def finished():
        nonlocal active
        if reply.error() == QNetworkReply.NoError and output.commit():
            state = "finished"
        else:
            state = "interrupted"
            output.cancelWriting()
        active = False
        update_download_state(download_id, state, written, written if state == "finished" else -1)
        owner._set_status("下载完成" if state == "finished" else "下载失败")
        owner._refresh_download_panel()
        reply.deleteLater()

    reply.readyRead.connect(receive)
    reply.finished.connect(finished)
    reply.destroyed.connect(interrupted)


class DownloadsPanel(QFrame, _PanelMixin):
    """下载管理面板（卡片内嵌悬浮 QFrame，与历史/收藏弹窗同格式）

    H2 修复：异步加载，统一基类 _PanelMixin。
    弹窗格式统一：原为 QDialog 独立窗口，现与历史面板一致 —
    浏览器卡片内悬浮、菜单按钮下方定位（owner._position_popup）。
    """

    def __init__(self, owner, parent=None):
        super().__init__(parent or owner)
        self._owner = owner
        self.setObjectName("downloadsPanel")
        self._loader = AsyncDataLoader(self)
        self._items_cache: list = []
        self._setup_ui()

    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        def _header_actions(header: QHBoxLayout, _colors):
            self._btn_refresh = QPushButton("刷新", self)
            self._btn_refresh.clicked.connect(self._reload)
            header.addWidget(self._btn_refresh)

        root.addLayout(
            build_header(
                self, self._owner, "下载管理",
                icon=FluentIcon.DOWNLOAD, actions=_header_actions,
            )
        )

        self._list = QListWidget(self)
        root.addWidget(self._build_results(), 1)

        def _footer_actions(footer: QHBoxLayout):
            self._btn_open_folder = QPushButton("打开下载目录", self)
            self._btn_clear = QPushButton("清空记录", self)
            self._btn_open_folder.clicked.connect(self._open_download_dir)
            self._btn_clear.clicked.connect(self._clear)
            footer.addWidget(self._btn_open_folder)
            footer.addWidget(self._btn_clear)

        root.addLayout(build_footer(_footer_actions))

        apply_panel_theme(self, self._owner)

    def _list_query(self):
        return "downloads", {"limit": 100}

    def _render_items(self):
        """同步渲染缓存"""
        self._list.clear()
        if not self._items_cache:
            self._show_message("暂无下载记录")
            return
        for d in self._items_cache:
            item = QListWidgetItem()
            widget = _DownloadItemWidget(d, self._owner)
            item.setSizeHint(widget.sizeHint())
            item.setData(Qt.UserRole, d.get("path", ""))
            self._list.addItem(item)
            self._list.setItemWidget(item, widget)

    def _open_download_dir(self):
        """打开默认下载目录（不存在则提示）"""
        path = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
        if path and Path(path).exists():
            if open_folder(path):
                self._owner._set_status(f"已打开下载目录: {path}")
            else:
                self._owner._set_status(f"打开下载目录失败: {path}")
        else:
            self._owner._set_status("下载目录不存在")

    def _clear(self):
        from PyQt5.QtWidgets import QMessageBox

        if (
            QMessageBox.question(self, "清空下载", "确定要清空全部下载记录吗？")
            == QMessageBox.Yes
        ):
            n = clear_downloads()
            self._reload()
            self._owner._set_status(f"已清空 {n} 条下载记录")

    def showEvent(self, event):
        super().showEvent(event)
        apply_panel_theme(self, self._owner)


def open_folder(path: str) -> bool:
    """N14 修复：跨平台打开文件夹

    Windows 用 os.startfile，其他平台用 webbrowser.open fallback。
    Returns True 成功打开。
    """
    if not path:
        return False
    try:
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        if os.path.exists(folder):
            if hasattr(os, "startfile"):
                os.startfile(folder)  # type: ignore[attr-defined]  # noqa: S606
            else:
                # Linux/macOS fallback：调用系统默认应用打开文件夹
                webbrowser.open(f"file:///{folder.replace(os.sep, '/')}")
            return True
    except Exception:
        pass
    return False


class _DownloadItemWidget(QWidget):
    """单个下载项：文件名 + 状态 + 进度条"""

    def __init__(self, data: dict, owner=None, parent=None):
        super().__init__(parent)
        c = theme_colors(owner)
        self._path = data.get("path", "")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(4)

        name = os.path.basename(self._path) or data.get("url", "下载")
        state_map = {
            "downloading": "下载中",
            "finished": "完成",
            "cancelled": "已取消",
            "interrupted": "中断",
        }
        state = state_map.get(data.get("state", ""), data.get("state", ""))

        row = QHBoxLayout()
        label = QLabel(name)
        label.setTextFormat(Qt.PlainText)
        label.setToolTip(self._path or name)
        label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        label.setStyleSheet(f"{font_css(c['ff'], c['fs'])} font-weight: 600; color: {c['text']};")
        row.addWidget(label, 1)

        state_label = QLabel(state)
        state_color = _STATE_COLORS.get(data.get("state", ""))
        state_label.setStyleSheet(
            f"{font_css(c['ff'], c['fs'])} color: {state_color or c['secondary']};"
        )
        row.addWidget(state_label)

        received = data.get("bytes_received", 0)
        total = data.get("bytes_total", 0)
        size_txt = (
            f"{received // 1024}KB / {total // 1024}KB"
            if total > 0
            else f"{received // 1024}KB"
        )

        if data.get("state") == "finished" and self._path:
            btn = QPushButton()
            btn.setIcon(FluentIcon.FOLDER.qicon())
            btn.setToolTip("打开所在文件夹")
            btn.setFixedSize(28, 28)
            btn.setStyleSheet(
                f"QPushButton {{ background: transparent; border: none; border-radius: 6px; }}"
                f"QPushButton:hover {{ background: {c['hover']}; }}"
            )
            btn.clicked.connect(lambda: open_folder(self._path))
            row.addWidget(btn)

        layout.addLayout(row)
        size = QLabel(size_txt, self)
        size.setStyleSheet(f"{font_css(c['ff'], max(10, c['fs'] - 2))} color: {c['secondary']};")
        layout.addWidget(size)
        if data.get("state") == "downloading":
            progress = QProgressBar(self)
            progress.setRange(0, 100 if total > 0 else 0)
            if total > 0:
                progress.setValue(min(100, int(received / total * 100)))
            progress.setTextVisible(False)
            progress.setFixedHeight(4)
            progress.setStyleSheet(
                f"QProgressBar {{ background: {c['border']}; border: none; border-radius: 2px; }}"
                f"QProgressBar::chunk {{ background: {c['accent']}; border-radius: 2px; }}"
            )
            layout.addWidget(progress)


def show_downloads_panel(owner):
    """从浏览器卡片打开下载面板（单例复用 + 主题刷新 + 卡片内定位）

    与历史/收藏面板同格式：position=True → owner._position_popup 在
    菜单按钮下方定位，卡片内悬浮显示。
    """
    show_singleton_panel(
        owner, "_downloads_panel",
        factory=lambda o: DownloadsPanel(o, o),
        position=True,
    )
