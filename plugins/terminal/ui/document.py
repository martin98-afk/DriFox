"""生成可离线加载的终端文档，脚本权限由打包内容的摘要决定。"""

import base64
from functools import lru_cache
import hashlib
from pathlib import Path
import re

from PyQt5.QtCore import QDir, QTemporaryFile, QUrl

from app.utils.web_channel_client import web_channel_script


@lru_cache(maxsize=4)
def terminal_document(background: str = "#16191d") -> bytes:
    web = Path(__file__).resolve().parents[1] / "web"
    scripts = {
        "xterm_js": (web / "vendor/xterm.js").read_text(encoding="utf-8"),
        "fit_js": (web / "vendor/fit.js").read_text(encoding="utf-8"),
        "webchannel_js": web_channel_script(),
        "terminal_js": (web / "terminal.js").read_text(encoding="utf-8"),
    }
    hashes = []
    for name, source in scripts.items():
        # 浏览器会规范化 CRLF，再对内联脚本验 CSP。结束标签不能截断脚本。
        source = re.sub(r"</script", r"<\\/script", source.replace("\r\n", "\n").replace("\r", "\n"), flags=re.I)
        scripts[name] = source
        digest = base64.b64encode(hashlib.sha256(source.encode()).digest()).decode("ascii")
        hashes.append(f"'sha256-{digest}'")
    values = {
        **scripts,
        "script_hashes": " ".join(hashes),
        "xterm_css": (web / "vendor/xterm.css").read_text(encoding="utf-8"),
        "background": background,
    }
    template = (web / "terminal.html").read_text(encoding="utf-8")
    return re.sub(r"\{\{(\w+)\}\}", lambda match: values[match[1]], template).encode()


def terminal_document_url(parent, background: str = "#16191d") -> QUrl:
    # 临时文档由视图持有，销毁视图时自动回收。避免 data URL 的页面大小上限。
    document = QTemporaryFile(QDir.temp().filePath("drifox-terminal-XXXXXX.html"), parent)
    if not document.open():
        raise OSError(document.errorString())
    try:
        content = terminal_document(background)
        if document.write(content) != len(content) or not document.flush():
            raise OSError(document.errorString())
        return QUrl.fromLocalFile(document.fileName())
    finally:
        document.close()



def _render_document(template_name: str, scripts: dict, values: dict) -> bytes:
    web = Path(__file__).resolve().parents[1] / "web"
    hashes = []
    for name, source in scripts.items():
        # 浏览器会规范化 CRLF，再对内联脚本验 CSP。结束标签不能截断脚本。
        source = re.sub(r"</script", r"<\\/script", source.replace("\r\n", "\n").replace("\r", "\n"), flags=re.I)
        scripts[name] = source
        digest = base64.b64encode(hashlib.sha256(source.encode()).digest()).decode("ascii")
        hashes.append(f"'sha256-{digest}'")
    values = {**scripts, **values, "script_hashes": " ".join(hashes)}
    template = (web / template_name).read_text(encoding="utf-8")
    return re.sub(r"\{\{(\w+)\}\}", lambda match: values[match[1]], template).encode()


@lru_cache(maxsize=4)
def tasks_document(background: str = "#181d22") -> bytes:
    web = Path(__file__).resolve().parents[1] / "web"
    return _render_document(
        "tasks.html",
        {
            "webchannel_js": web_channel_script(),
            "tasks_js": (web / "tasks.js").read_text(encoding="utf-8"),
        },
        {"background": background},
    )


def tasks_document_url(parent, background: str = "#181d22") -> QUrl:
    document = QTemporaryFile(QDir.temp().filePath("drifox-tasks-XXXXXX.html"), parent)
    if not document.open():
        raise OSError(document.errorString())
    try:
        content = tasks_document(background)
        if document.write(content) != len(content) or not document.flush():
            raise OSError(document.errorString())
        return QUrl.fromLocalFile(document.fileName())
    finally:
        document.close()
