"""只允许在桌面选择共享范围，新目录默认只读。"""

from pathlib import Path

from PyQt5.QtCore import QUrl
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QFileDialog, QHBoxLayout

from .core.bridge import project_folder
from .core.files import inbox, shared_folders
from .settings_layout import box, button, label


class ShareActions:
    def _toggle_shares(self):
        if self._shares.isHidden():
            self._render_shares()
            self._shares.show()
        else:
            self._shares.hide()

    def _render_shares(self, notice=""):
        rows = self._share_rows
        while rows.count():
            widget = rows.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        data = self._service.auth.data_dir().resolve()
        shared = shared_folders(self._service.config().get("file_roots"), data)
        bar, controls = box(QHBoxLayout)
        controls.addWidget(button("打开收发箱", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(inbox(data))))))
        controls.addStretch()
        controls.addWidget(button("将当前项目加入额外共享", lambda: self._add_folder(project_folder())))
        controls.addWidget(button("添加目录", self._choose_folder))
        rows.addWidget(bar)
        rows.addWidget(label("当前会话项目自动只读，无需添加。额外共享默认只读；允许编辑后，所有已配对设备都能上传和修改。"))
        if notice:
            rows.addWidget(label(notice, "error"))
        for path, writable in shared.items():
            row, line = box(QHBoxLayout)
            line.addWidget(label(f"{'可编辑' if writable else '只读'} · {path}"), 1)
            toggle = "改为只读" if writable else "允许编辑"
            line.addWidget(button(toggle, lambda _, p=path, w=writable: self._change_folder(p, not w)))
            line.addWidget(button("移除", lambda _, p=path: self._change_folder(p, None), "link"))
            rows.addWidget(row)
        rows.setContentsMargins(0, 0, 0, 14)

    def _choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "向已配对设备共享文件夹（只读）")
        if path:
            self._add_folder(path)

    def _add_folder(self, path):
        if not path or not Path(path).is_dir():
            self._render_shares("没有可用的项目目录，请使用「添加目录」。")
            return
        self._change_folder(Path(path).resolve(), False, adding=True)

    def _change_folder(self, path, writable, adding=False):
        data = self._service.auth.data_dir().resolve()
        shared = shared_folders(self._service.config().get("file_roots"), data)
        if adding:
            if not shared_folders([{"path": str(path)}], data):
                self._render_shares("请选择具体文件夹，不能共享磁盘根目录、整个用户目录或远程服务数据目录。")
                return
            if any(path.is_relative_to(r) or r.is_relative_to(path) for r in shared):
                self._render_shares("与已有共享目录重叠，请先移除原共享或选择其他目录。")
                return
        if writable is None:
            shared.pop(path, None)
        else:
            shared[path] = writable
        values = [{"path": str(p), "write": w} for p, w in shared.items()]
        saved = self._service.write_fields({"file_roots": values})
        self._render_shares("" if saved else "保存共享设置失败，请重试。")
