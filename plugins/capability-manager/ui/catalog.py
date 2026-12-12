"""只读工具目录。仅记录名称、说明与参数说明，不保存可执行对象和配置值。"""

import ast
import hashlib
import json
from pathlib import Path

from loguru import logger


def describe(name, label, desc, schema):
    schema = schema if isinstance(schema, dict) else {}
    fn = schema.get("function") or schema
    params = fn.get("parameters") or fn.get("input_schema") or {}
    required = params.get("required", [])
    fields = [
        {"name": key, "type": prop.get("type", ""), "required": key in required, "detail": prop.get("description", "")}
        for key, prop in (params.get("properties") or {}).items()
        if isinstance(prop, dict)
    ]
    return {
        "id": name,
        "label": label or name,
        "detail": desc or fn.get("description", ""),
        "help": fn.get("description", ""),
        "params": fields,
    }


def static_tools(folder):
    # 未曾开启的插件仅解析字面量，不导入模块、不调用 register。
    for path in sorted(folder.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except OSError, UnicodeError, SyntaxError:
            continue
        literals = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                try:
                    literals[node.targets[0].id] = ast.literal_eval(node.value)
                except ValueError, TypeError:
                    pass
        for node in ast.walk(tree):
            if (
                not isinstance(node, ast.Call)
                or not isinstance(node.func, ast.Attribute)
                or node.func.attr != "register"
            ):
                continue
            args = {kw.arg: kw.value for kw in node.keywords}
            args.update(zip(("name", "schema"), node.args))

            def get(key, fields=args, known=literals):
                item = fields.get(key)
                if isinstance(item, ast.Name):
                    return known.get(item.id)
                try:
                    return ast.literal_eval(item)
                except ValueError, TypeError:
                    return None

            name = get("name")
            if isinstance(name, str) and name and "schema" in args:
                try:
                    yield describe(name, get("cn_name"), get("description"), get("schema"))
                except TypeError, AttributeError:
                    continue


class ToolCatalog:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.known = {}

    def items(self, plugin, live, enabled, disabled):
        folder = Path(plugin.path) / "tools"
        stamp = [(f.name, f.stat().st_mtime_ns, f.stat().st_size) for f in sorted(folder.glob("*.py"))]
        key = hashlib.sha256(str(folder.resolve()).encode()).hexdigest()
        cache = self.folder / (key + ".json")
        fingerprint = str((plugin.version, stamp))
        previous = self.known.get(key)
        if previous is None and cache.is_file():
            try:
                previous = json.loads(cache.read_text(encoding="utf8"))
            except OSError, ValueError:
                pass
        rows = {}
        if not enabled or disabled:
            if (
                isinstance(previous, dict)
                and previous.get("version") == fingerprint
                and isinstance(previous.get("rows"), dict)
            ):
                rows.update(previous["rows"])
            else:
                rows.update({r["id"]: r for r in static_tools(folder)})
            if enabled:
                rows = {k: v for k, v in rows.items() if k in disabled}
        if enabled:
            for reg in live:
                try:
                    rows[reg.name] = describe(reg.name, reg.display_cn_name, reg.description, reg.schema)
                except AttributeError, TypeError:
                    rows[reg.name] = describe(reg.name, reg.name, reg.description, {})
        for name in disabled:
            rows.setdefault(name, describe(name, name, "暂无说明", {}))
        current = {"version": fingerprint, "rows": rows}
        self.known[key] = current
        if rows and live and enabled and current != previous:
            try:
                from PyQt5.QtCore import QSaveFile, QIODevice

                self.folder.mkdir(parents=True, exist_ok=True)
                payload = json.dumps(current, ensure_ascii=False).encode("utf8")
                out = QSaveFile(str(cache))
                if out.open(QIODevice.WriteOnly) and out.write(payload) == len(payload):
                    out.commit()
            except (OSError, TypeError, ValueError) as exc:
                logger.debug(f"工具目录缓存不可写：{exc}")
        return [dict(rows[k]) for k in sorted(rows)]
