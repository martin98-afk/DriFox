"""可交互的示例数据。替换数据源时保留稳定 ID、版本和完整行值。"""

from PyQt5.QtCore import pyqtSignal

from .webui import WebUIPage


class PluginPage(WebUIPage):
    title = "任务列表"
    closed = pyqtSignal()

    def __init__(self, parent=None):
        self._rev = 0
        self._rows = {str(i): {"id": str(i), "title": f"示例任务 {i + 1}", "done": False} for i in range(500)}
        super().__init__(parent)

    def build(self):
        self.emit("data", self.rpc_snapshot())

    def rpc_snapshot(self):
        return {"rev": self._rev, "title": self.title, "items": list(self._rows.values())}

    def rpc_toggle(self, row_id: str):
        old = self._rows[row_id]
        row = {**old, "done": not old["done"]}
        self._rows[row_id] = row
        base = self._rev
        self._rev += 1
        self.emit_rows("edits", base=base, rev=self._rev, rows={row_id: row})

    def show_card(self):
        self.show()

    refresh_theme = WebUIPage.refresh_style
