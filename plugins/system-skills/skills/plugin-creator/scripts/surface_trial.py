"""只在临时副本入口附加观测。截图和统计来自独立桌面，不写回草稿。"""

import json
import runpy
import shutil
import tempfile
from pathlib import Path
from uuid import uuid4


def trial(draft, host, report=None, *, output=None):
    helpers = runpy.run_path(str(Path(__file__).with_name("frontend_trial.py")))
    out = output if output is not None else helpers["_archive"](draft)
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        target = base / "plugins" / draft.name
        shutil.copytree(draft, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        entry = target / "ui/__init__.py"
        driver = Path(__file__).with_name("surface_driver.py")
        entry.write_bytes(entry.read_bytes() + b"\n" + driver.read_bytes())
        helpers["_save"](
            base / "app.config",
            {"General": {"UseSystemKeyring": False, "SecretMode": "none", "AutoCheckUpdate": False}},
        )
        result = helpers["desktop"](base, host, 35)
        folder = out / ("rev-" + uuid4().hex)
        folder.mkdir(parents=True)
        for size in ("wide", "narrow"):
            shutil.copyfile(base / f"{size}.png", folder / f"{size}.png")
        helpers["_save"](folder / "report.json", result)
        helpers["_save"](
            folder / "preview.json", dict(plugin=draft.name, key=draft.name, position="surface", title=draft.name)
        )
        if report is not None:
            report.update(result, folder=str(folder))
        return f"原窗口离屏试运行完成，宽窄截图和逐项绘制统计已保存到 {folder}。未安装。\n" + json.dumps(
            result, ensure_ascii=False
        )
