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
    engine = root / "drifox-zero"
    import json
    import sys

    sys.path[:0] = [str(engine), str(root)]
    from drifox_zero import configure

    configure(root)
    from drifox_zero import sdk
    from drifox_zero.distribution import bundled

    from tools.eol_guard import write_text_keep_eol

    # 同步完整标准库引擎。只带能力描述，不复制应用插件或依赖其运行环境。
    sources = {
        path.relative_to(engine).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted((engine / "drifox_zero").rglob("*.py"))
    }
    sources["drifox_zero/node.cjs"] = (engine / "drifox_zero/node.cjs").read_text(encoding="utf-8")
    declarations = {"provides": {}, "surfaces": {}}
    for plugin in bundled().values():
        for key, items in declarations.items():
            items.update(plugin["system_services"].get(key, {}))
    manifest = {"name": "testkit", "system_services": declarations, "capabilities": []}
    sources["plugins/testkit/.drifox-plugin/plugin.json"] = (
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )
    sources["plugins/testkit/services/__init__.py"] = "def register_system(services):\n    pass\n"
    # 只提取内嵌面板的登记和查询；其余 UI 注册表依赖桌面宿主。
    ui = (root / "plugins/qt_frontend/ui_plugin_registry.py").read_text(encoding="utf-8")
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
        "    def __init__(self, plugin='demo'):",
        "        self.plugin = plugin",
        "        self._card_inline_panels = {}",
        "",
        "    def __getitem__(self, key):",
        "        if key != 'ui.slots':",
        "            raise KeyError(key)",
        "        return self._slots",
        "",
        "    def _slots(self, action, *, slot='', entry_id='', **kwargs):",
        "        if action == 'list':",
        "            return [{'id': 'message:inline', 'required': ['widget_class']}]",
        "        if slot != 'message:inline' or not entry_id:",
        "            raise ValueError(slot)",
        "        if action == 'unregister':",
        "            return self._card_inline_panels.pop(entry_id, None) is not None",
        "        if action != 'register' or entry_id in self._card_inline_panels:",
        "            raise ValueError(entry_id)",
        "        self._add(self.plugin, entry_id, **kwargs)",
        "        return True",
    ]
    for name in ("register_card_inline_panel", "get_card_inline_panel", "get_card_inline_panels"):
        parts.extend(["", "    " + ast.get_source_segment(ui, methods[name]).replace("def register_card_inline_panel(", "def _add(")])
    sources["panel_registry.py"] = "\n".join(parts) + "\n"
    provisional = sorted(name for name in sdk.__all__ if sdk.sdk_stability(name) == "provisional")
    sdk_doc = skill / "references/sdk-provisional.md"
    sdk_source = (
        "# 临时 SDK 符号\n\n"
        "由 `scripts/sync_offline_testkit.py` 从宿主导出。通过 `drifox_zero.sdk` 按需导入，"
        "签名可能变化，先在目标版本验证。原生 UI 见 `ui-plugin-creator/references/native-controls.md`。"
        "持有宿主状态或执行动作仍需对应的声明能力。\n\n" + "".join(f"- `{name}`\n" for name in provisional)
    )

    stale = []
    outputs = {kit / name: source for name, source in sources.items()}
    outputs[sdk_doc] = sdk_source
    for path in (kit / "drifox_zero").rglob("*.py"):
        if path not in outputs:
            if check:
                stale.append(str(path.relative_to(skill)))
            else:
                path.unlink()
    for target, source in outputs.items():
        if target.exists() and target.read_text(encoding="utf-8") == source:
            continue
        if check:
            stale.append(str(target.relative_to(skill)))
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            write_text_keep_eol(target, source)
    if stale:
        parser.exit(1, "需要重新同步：" + ", ".join(stale) + "\n")


if __name__ == "__main__":
    main()
