"""独立界面进程的 stdio 契约。只传界面数据，宿主自行选择原生视图实现。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from ._source_file import read_manifest_bytes
from ._stdio_service import StdioSpec, StdioWorker, encode_request


def uses_stdio_ui(manifest):
    config = manifest.get("ui_worker")
    return isinstance(config, dict) and "stdio" in config


@dataclass(frozen=True)
class ViewSpec:
    stdio: StdioSpec
    view: str
    title: str
    timeout: float

    @classmethod
    def parse(cls, manifest):
        config = manifest.get("ui_worker")
        if not isinstance(config, dict) or set(config) - {"stdio", "view", "title", "timeout_ms"}:
            raise ValueError("ui_worker.stdio 仅支持视图类型、标题和超时")
        if {"ui_process", "service_process", "system_services", "ui_atomic_layout"}.intersection(manifest):
            raise ValueError("stdio 界面不能混用其它入口")
        if manifest.get("capabilities") != [] or manifest.get("components") != {"ui": True}:
            raise ValueError("stdio 界面只接受 ui 和空能力列表")
        view = config.get("view", "controls")
        title = config.get("title", manifest.get("name"))
        timeout = config.get("timeout_ms", 5000)
        if view not in ("controls", "appkit"):
            raise ValueError("ui_worker.view 需要 controls 或 appkit")
        if not isinstance(title, str) or not title.strip() or len(title) > 80 or not title.isprintable():
            raise ValueError("界面标题无效")
        if type(timeout) is not int or not 100 <= timeout <= 60000:
            raise ValueError("界面超时须在 100 到 60000 毫秒之间")
        return cls(StdioSpec.parse(config.get("stdio")), view, title, timeout / 1000)


def key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,63}", value):
        raise ValueError("无效控件或绑定名称")
    return value


def bindings(data):
    if not isinstance(data, dict) or len(data) > 128:
        raise ValueError("界面状态最多 128 项")
    for name, value in data.items():
        key(name)
        if type(value) is bool or (type(value) is int and abs(value) <= 2**53 - 1):
            continue
        if not isinstance(value, str) or len(value) > 16384:
            raise ValueError("状态仅允许文本、布尔值或安全整数")
    if len(json.dumps(data, ensure_ascii=False).encode()) > 256 * 1024:
        raise ValueError("界面状态过大")
    return data


def controls(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 128:
        raise ValueError("必须声明 1 至 128 个控件")
    ids = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"id", "type", "bind", "text", "placeholder", "enabled", "visible"}:
            raise ValueError("控件属性无效")
        name, kind = key(row.get("id")), row.get("type")
        if name in ids or kind not in ("label", "input", "textarea", "button", "checkbox", "number"):
            raise ValueError("重复控件 ID 或不支持的控件类型")
        ids.add(name)
        for field in ("bind", "enabled", "visible"):
            if field in row:
                key(row[field])
        for field in ("text", "placeholder"):
            text = row.get(field, "")
            if not isinstance(text, str) or len(text) > 1024:
                raise ValueError("无效的控件文字")
        if kind in ("input", "textarea", "checkbox", "number") and "bind" not in row:
            raise ValueError("输入控件必须绑定状态")
    return rows


def validate_result(data, view, *, mount):
    if not isinstance(data, dict) or set(data) - {"controls", "defaults", "patch"}:
        raise ValueError("界面响应需要 controls、defaults 或 patch")
    bindings(data.get("patch", {}))
    if mount:
        bindings(data.get("defaults", {}))
        if view == "controls":
            controls(data.get("controls"))
        elif "controls" in data:
            raise ValueError("原生视图自行创建控件")
    elif set(data) != {"patch"}:
        raise ValueError("事件只能返回局部更新")
    return data


class ViewProcess:
    """每个实际视图有一个独立实例。只在调用者的后台线程启动、收发与回收。"""

    def __init__(self, path, name, spec, lifetime, *, authorize=None):
        from ._service_code import revision
        from .process_service import snapshot_files

        self.spec = spec
        self.manifest = path / ".drifox-plugin/plugin.json"
        raw = read_manifest_bytes(self.manifest)
        info = json.loads(raw)
        if info.get("name") != name or ViewSpec.parse(info) != spec:
            raise PermissionError("界面声明已改变")
        executable = spec.stdio.executable(path)
        versions = {}

        def check():
            if raw != read_manifest_bytes(self.manifest) or spec.stdio.executable(path) != executable:
                raise PermissionError("界面清单或运行时授权已改变")
            if authorize is not None:
                authorize()

        self.worker = StdioWorker(
            path,
            ("ui:ui",),
            spec.timeout,
            spec.stdio,
            executable,
            lifetime,
            component="ui",
            revisions=versions,
            before_start=check,
        )
        self.check = check

        def verify():
            current = {
                file.relative_to(path): revision(data) for file, data in snapshot_files(path, "ui", private=True)
            }
            if versions != current:
                raise RuntimeError("界面试载期间源码已改变")
            check()

        self.verify = verify

    def send(self, message):
        mount = message["type"] == "mount"
        self.check()
        if mount:
            self.worker.call("health")
        response = self.worker.request(encode_request("ui:ui", [message], {}))
        result = validate_result(response, self.spec.view, mount=mount)
        self.verify()
        if mount:
            self.verify = self.check
        return result

    def close(self):
        self.worker.close()
