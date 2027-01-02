"""在全新目录生成能被 DriFox 加载的 UI 插件，保留现有目录和用户数据。"""

import argparse
import json
import re
import shutil
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "assets"
UI_MODES = ("native", "web", "web-list", "surface")
POSITIONS = ("left", "right", "bottom", "full", "completion", "window")


def registration(name: str, title: str, position: str) -> str:
    slot = "window" if position == "window" else "card:floating"
    container = "" if position == "window" else f', container="{position}"'
    call = f'registry["ui.slots"]("register", slot="{slot}", entry_id=NAME, widget_class=PluginPage, title=TITLE{container})'
    return f"""NAME = {name!r}
TITLE = {title!r}


def register_ui(registry):
    import json
    from pathlib import Path
    from .page import PluginPage as Page

    settings = Path(__file__).with_name("studio-choice.json")
    if settings.is_file() and callable(getattr(Page, "apply_studio_choice", None)):
        class PluginPage(Page):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.apply_studio_choice(json.loads(settings.read_bytes())["selected"])
    else:
        PluginPage = Page

    PluginPage.title = TITLE
    {call}
"""


def scaffold(root: Path, title: str, position: str, ui: str, *, canonical: bool = False) -> None:
    name = root.name
    if not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", name) or name.startswith("system-") or name == "command":
        raise ValueError("目录名请用小写英文字母开头，仅用小写字母、数字和短横线，避开系统保留名称")
    if not title or not title.isprintable():
        raise ValueError("请输入单行插件标题")
    root.mkdir(parents=True, exist_ok=False)
    page = root / "ui" / "pyqt5" if canonical else root / "ui"
    page.mkdir(parents=True)
    if ui == "surface":
        shutil.copyfile(ASSETS / "starter_surface.py", page / "__init__.py")
    else:
        (page / "__init__.py").write_bytes(registration(name, title, position).encode())
    template = ASSETS / "web_list" if ui == "web-list" else ASSETS
    starter = "page.py" if ui == "web-list" else f"starter_{ui}.py"
    if ui != "surface":
        shutil.copyfile(template / starter, page / "page.py")
    if ui in ("web", "web-list"):
        shutil.copytree(ASSETS / "webui", page / "webui", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for asset in ("view.js", "view.css"):
            shutil.copyfile(template / asset, page / asset)

    manifest = {
        "name": name,
        "display_name": {"zh": title},
        "description": title,
        "version": "0.1.0",
        "components": {"ui": True},
        "frontends": ["pyqt5"],
        "api_version": 2,
        "capabilities": ["ui.surfaces" if ui == "surface" else "ui.slots"],
    }
    # 最后写清单，避免监视器加载一半的代码。
    path = root / ".drifox-plugin" / "plugin.json"
    path.parent.mkdir()
    path.write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="不存在的插件目录，例如 /tmp/quick-notes")
    parser.add_argument("--title", required=True)
    parser.add_argument("--position", choices=POSITIONS, required=True)
    parser.add_argument("--ui", choices=UI_MODES, default="native")
    parser.add_argument("--canonical", action="store_true", help="使用 ui/pyqt5/ 运行时目录；旧工作台默认保持 ui/")
    args = parser.parse_args()
    try:
        scaffold(args.directory, args.title.strip(), args.position, args.ui, canonical=args.canonical)
    except FileExistsError:
        parser.error("目标已存在，未覆盖。修改插件时请直接编辑原代码。")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if args.ui == "surface":
        print(f"已生成 {args.directory} 的原位装饰。用 plugin_workspace 的 trial 和 ui=surface 试运行。")
        return
    print(f"已生成 {args.directory} ({args.position}, {args.ui})，请替换示例功能并用 preview_ui.py 验证。")


if __name__ == "__main__":
    main()
