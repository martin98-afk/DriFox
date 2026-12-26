"""终端文档脱离引擎资源协议后仍保有脚本白名单和页面生命周期。"""

import base64
import hashlib
from pathlib import Path

from bs4 import BeautifulSoup
from PyQt5 import sip
from PyQt5.QtCore import QObject

from plugins.terminal.ui.document import terminal_document_url


def test_terminal_assets_and_lifetime():
    owner = QObject()
    path = Path(terminal_document_url(owner).toLocalFile())
    try:
        html = BeautifulSoup(path.read_bytes(), "html.parser", from_encoding="utf-8")
        scripts = html.find_all("script")
        assert len(scripts) == 4
        assert not html.select("[src], link[href]")
        hashes = [
            "'sha256-" + base64.b64encode(hashlib.sha256(script.string.encode()).digest()).decode() + "'"
            for script in scripts
        ]
        policy = html.find("meta", attrs={"http-equiv": "Content-Security-Policy"})["content"]
        assert policy.split("; ")[1].split() == ["script-src", *hashes]
    finally:
        sip.delete(owner)
    assert not path.exists()


def test_ui_and_tool_share_tasks_without_exposing_a_top_level_ui(monkeypatch):
    """扫描终端插件不能改变后续插件解析 ui 的位置。"""
    import importlib.util
    import sys

    root = Path(__file__).resolve().parents[2] / "plugins/terminal"
    monkeypatch.setattr(sys, "path", [entry for entry in sys.path if entry != str(root)])
    owners = []
    for path in [root / "tools/background_task.py", root / "ui/page.py"]:
        spec = importlib.util.spec_from_file_location("terminal_path_probe", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert str(root) not in sys.path
        owners.append(module.manager)
    assert owners[0] is owners[1]
