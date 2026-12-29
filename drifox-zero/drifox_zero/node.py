"""Node 宿主的可选本地调用。只有明确同意委托的已发布服务才能构成路由。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import FunctionType

BRIDGE = Path(__file__).with_suffix(".cjs")


def forward_local(service: str):
    """该入口对下游明确发布的普通操作作透明转发。保留 @ 开头的宿主请求。"""
    def mark(action):
        action.__zero_forward__ = service
        return action

    return mark


def local_action(operation: str, service: str, *, outcome=False):
    """声明 (operation, payload) 对纯函数 service(payload) 的直接调用语义。"""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", operation):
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
    if (source is None or source.plugin != service_owner(cid) or source.trial_entries is not None
            or not source._live() or not source._dependencies_live()):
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
            plugin = runtime.manager.get_plugin(leaf.plugin)
            worker = getattr(leaf.root, "worker", None)
            if plugin is None or worker is None or not worker.stdio or worker.stdio.runtime != "node":
                continue
            export = target.split(":", 1)[1]
            modules = plugin.manifest.get("node_local")
            if not isinstance(modules, dict) or export not in modules or target not in worker.ids:
                continue
            filename = modules[export]
            if not isinstance(filename, str) or not re.fullmatch(r"[\w-]+\.(mjs|mts)", filename, re.ASCII):
                continue
            yield {
                "operation": operation, "chain": [*chain, target], "file": filename, "outcome": outcome
            }, [*scopes, leaf.scope]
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
            send({"zero": "revoke"})

    with runtime.registry._lock:
        rows, sources = [], set()
        for row, scopes in _routes(runtime, entry):
            rows.append(row)
            sources.update(scopes)
        for scope in sources:
            scope.on_dispose(revoke)
    send({"zero": "bindings", "routes": rows})
