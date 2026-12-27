"""启动路径与首次消息卡加载不能依赖 Qt WebEngine。"""

import os
from pathlib import Path
import subprocess
import sys


def test_chat_card_starts_without_qt_webengine(qapp):
    script = """
import sys
from tests._desktop_isolation import isolate_desktop
isolate_desktop()
class Guard:
    def find_spec(self, name, path=None, target=None):
        if name.startswith("PyQt5.QtWebEngine"):
            raise ImportError(name)
sys.meta_path.insert(0, Guard())
import main
from PyQt5.QtWidgets import QApplication
from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
app = QApplication([])
card = CodeWebViewer()
card.deleteLater()
"""
    subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1], env=os.environ.copy(),
                   timeout=30, check=True)
