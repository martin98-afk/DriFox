"""在 DriFox 仓库内刷新技能携带的测试源码。--check 检测契约漂移。"""

import argparse
import ast
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    skill = Path(__file__).resolve().parents[1]
    root = skill.parents[3]
    kit = skill / "assets/offline_testkit"
    paths = (
        "app/plugins/contracts/capabilities.py",
        "app/plugins/capabilities/catalog.py",
        "app/plugins/capabilities/pool.py",
        "app/plugins/capabilities/registry.py",
    )
    sources = {path: (root / path).read_text(encoding="utf-8") for path in paths}
    # 只提取内嵌面板的登记和查询；其余 UI 注册表依赖桌面宿主。
    ui = (root / "app/plugins/registries/ui_plugin_registry.py").read_text(encoding="utf-8")
    classes = {node.name: node for node in ast.parse(ui).body if isinstance(node, ast.ClassDef)}
    methods = {node.name: node for node in classes["UIPluginRegistry"].body if isinstance(node, ast.FunctionDef)}
    parts = [
        '"""由 sync_offline_testkit.py 从宿主生成，用于测试内嵌面板的注册结果。"""',
        "from dataclasses import dataclass, field",
        "from typing import Any, Callable, Dict, List, Optional",
        "",
        "",
        "@dataclass(frozen=True)",
        ast.get_source_segment(ui, classes["CardInlinePanelInfo"]),
        "",
        "",
        "class PanelRegistry:",
        "    def __init__(self):",
        "        self._card_inline_panels = {}",
    ]
    for name in ("register_card_inline_panel", "get_card_inline_panel", "get_card_inline_panels"):
        parts.extend(["", "    " + ast.get_source_segment(ui, methods[name])])
    sources["panel_registry.py"] = "\n".join(parts) + "\n"
    import sys
    sys.path.insert(0, str(root))
    from tools.eol_guard import write_text_keep_eol

    stale = []
    for name, source in sources.items():
        target = kit / name
        if target.exists() and target.read_text(encoding="utf-8") == source:
            continue
        if check:
            stale.append(name)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            write_text_keep_eol(target, source)
    if stale:
        parser.exit(1, "需要重新同步：" + ", ".join(stale) + "\n")


if __name__ == "__main__":
    main()
