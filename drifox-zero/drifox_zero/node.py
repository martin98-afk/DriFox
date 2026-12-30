"""Node 宿主的可选本地调用。只有明确同意委托的已发布服务才能构成路由。"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from types import FunctionType

BRIDGE = Path(__file__).with_suffix(".cjs")


_MODULE = re.compile(r"[\w-]+\.(mjs|mts)", re.ASCII)


def validate_modules(manifest):
    """静态检查只验证委托声明，不执行模块，也不把清单当宿主授权。"""
    modules = manifest["node_local"]
    process = manifest.get("service_process")
    stdio = process.get("stdio") if isinstance(process, dict) else None
    if not isinstance(stdio, dict) or stdio.get("runtime") != "node":
        raise ValueError("node_local 仅支持 Node stdio 服务")
    actions = process.get("actions")
    if not isinstance(modules, dict) or not modules or not isinstance(actions, list):
        raise ValueError("node_local 需要操作名到本地模块的非空映射")
    for action, filename in modules.items():
        if action not in actions or not isinstance(filename, str) or not _MODULE.fullmatch(filename):
            raise ValueError("node_local 必须映射已发布的操作到 services 下的单个 .mjs 或 .mts 文件")


def _module_hash(worker, filename):
    # 只信任通过真实注册和探测的这一代源码快照。磁盘上另一代的同名文件不能参与绑定。
    from .loaders._service_code import revision
    from .loaders._source_file import read_source

    relative = Path("services") / filename
    with worker._state:
        image = worker._current
        if worker._closed or not worker._published or image is None or not image.revisions:
            return None
        expected = image.revisions.get(relative)
    if expected is None:
        return None
    limit = 2 * 1024 * 1024
    try:
        data = read_source(image.path.resolve(strict=True) / relative, limit + 1, confined=True, private=True)
    except OSError:
        return None
    if len(data) > limit or revision(data) != expected:
        return None
    return hashlib.sha256(data).hexdigest()


def forward_local(service: str):
    """该入口对下游明确发布的普通操作作透明转发。保留 @ 开头的宿主请求。"""

    def mark(action):
        action.__zero_forward__ = service
        return action

    return mark


def local_action(operation: str, service: str, *, outcome=False):
    """声明 (operation, payload) 对纯函数 service(payload) 的直接调用语义。"""
    if type(outcome) is not bool or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", operation):
        raise ValueError("无效的本地操作名")

    def mark(action):
        action.__zero_routes__ = {**getattr(action, "__zero_routes__", {}), operation: (service, outcome)}
        return action

    return mark


def _binding(runtime, cid, parent=None):
    """在注册表锁内校验实际注入的同一代对象，不从清单推测授权。"""
    from .capabilities.catalog import service_owner

    surface = runtime.manager.ctx.surface
    entry = runtime.registry._entries.get((cid, surface))
    if entry is None or entry.publication is None:
        return None
    if parent is not None and not any(dep == cid and item is entry for dep, item in parent.dependencies):
        return None
    source = entry.publication()
    if (
        source is None
        or source.plugin != service_owner(cid)
        or source.trial_entries is not None
        or not source._live()
        or not source._dependencies_live()
    ):
        return None
    return source


def _routes(runtime, entry):
    # 转发链只有一个下游。最终分派器可以将不同操作委托给不同的叶子。
    chain, scopes = [], []
    cid, parent = entry, None
    while cid not in chain:
        publication = _binding(runtime, cid, parent)
        if publication is None:
            return
        chain.append(cid)
        scopes.append(publication.scope)
        fn = publication.actions[cid]
        if type(fn) is not FunctionType:
            return
        if next_id := getattr(fn, "__zero_forward__", None):
            parent, cid = publication, next_id
            continue
        for operation, (target, outcome) in getattr(fn, "__zero_routes__", {}).items():
            leaf = _binding(runtime, target, publication)
            if leaf is None or leaf.dependencies or target in chain:
                continue
            worker = getattr(leaf.root, "worker", None)
            if worker is None or not worker.stdio or worker.stdio.runtime != "node":
                continue
            export = target.split(":", 1)[1]
            modules = worker.manifest.get("node_local")
            if not isinstance(modules, dict) or export not in modules or target not in worker.ids:
                continue
            filename = modules[export]
            if not isinstance(filename, str) or not _MODULE.fullmatch(filename):
                continue
            yield (
                {"operation": operation, "chain": [*chain, target], "file": filename, "outcome": outcome},
                [*scopes, leaf.scope],
                worker,
            )
        return


def announce(runtime, entry, output):
    """仅供专用、单代 JSONL 宿主使用。作用域销毁时立即通知宿主撤销本地表。"""
    runtime[entry]  # 先走普通入口授权及审计
    revoked = False

    def send(message):
        output.write(json.dumps(message, separators=(",", ":")) + "\n")
        output.flush()

    def revoke():
        nonlocal revoked
        if not revoked:
            revoked = True
            try:
                send({"zero": "revoke"})
            except BrokenPipeError, ValueError:
                pass  # 宿主已经关闭管道

    with runtime.registry._lock:
        plans = list(_routes(runtime, entry))
        for scope in {scope for _, scopes, _ in plans for scope in scopes}:
            scope.on_dispose(revoke)
    rows = []
    for row, _, worker in plans:
        if digest := _module_hash(worker, row["file"]):
            rows.append({**row, "sha256": digest})
    send({"zero": "bindings", "routes": [] if revoked else rows})
