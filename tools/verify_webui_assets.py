"""资源包端到端验证：把 webui 复制进临时插件，验证 RPC/事件/虚拟列表。

不写进正式插件（验完即删），只验证资源包本身能否独立跑通。
"""

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shutil
import tempfile
from pathlib import Path

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication

ASSETS = Path("plugins/system-skills/skills/ui-plugin-creator/assets/webui").resolve()

VIEW_JS = """
const app = shell.mount({title: '验证页'});
drifox.on('boot', function (payload) {
    console.log('PROBE_BOOT ' + JSON.stringify(payload));
    const list = kit.list(app.clear(), {
        rowHeight: 56,
        key: function (item) { return item.id; },
        render: function (node, item) {
            node.textContent = '';
            node.appendChild(el('div', 'title', item.title));
        },
    });
    list.update(payload.items);
    console.log('PROBE_VIRTUAL ' + list.isVirtual());
    drifox.rpc('echo', {text: 'hi'}).then(function (res) {
        console.log('PROBE_RPC ' + JSON.stringify(res));
    }).catch(function (e) {
        console.log('PROBE_RPC_ERR ' + e.message);
    });
});
"""


def main():
    work = Path(tempfile.mkdtemp(prefix="webui-probe-"))
    ui_dir = work / "ui"
    ui_dir.mkdir()
    shutil.copytree(ASSETS, ui_dir / "webui")
    (ui_dir / "view.js").write_text(VIEW_JS, encoding="utf8")
    (ui_dir / "probe_page.py").write_text(
        "from .webui import WebUIPage\n"
        "\n"
        "class ProbePage(WebUIPage):\n"
        "    def rpc_echo(self, text=''):\n"
        "        return {'ok': True, 'echo': text}\n"
        "    def build(self):\n"
        "        self.emit('boot', {'items': [{'id': i, 'title': 'row %d' % i} for i in range(500)]})\n",
        encoding="utf8",
    )
    (ui_dir / "__init__.py").write_text("", encoding="utf8")

    sys.path.insert(0, str(work))
    import importlib

    importlib.invalidate_caches()
    module = importlib.import_module("ui.probe_page")

    app = QApplication.instance() or QApplication(sys.argv)
    page = module.ProbePage()
    page.resize(700, 600)
    page.show()

    logs = []
    verdict = {"ok": False}

    def collect(level, message, *_):
        logs.append(message)
        if "PROBE_VIRTUAL" in message:
            verdict["ok"] = True

    page._view.diagnosticMessage.connect(collect)
    page._view._view.consoleMessage.connect(lambda m: collect("log", m))

    def finish():
        app.quit()

    QTimer.singleShot(12000, finish)
    app.exec_()

    for line in logs:
        if line.startswith("PROBE"):
            print(line)
    missing = [p for p in ("PROBE_BOOT", "PROBE_VIRTUAL", "PROBE_RPC") if not any(x.startswith(p) for x in logs)]
    print("MISSING:", missing or "none")
    shutil.rmtree(work, ignore_errors=True)
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
