"""一个分发目录只有一份跨进程能力目录。执行端仅接受目录中归本端的发布。"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from types import SimpleNamespace

from .capabilities import catalog
from .capabilities.bootstrap import ensure_registered, ensure_runtime
from .capabilities.references import References
from .capabilities.registry import CapabilityRegistry
from .distribution import installed, root
from .duplex import DuplexChannel


def directory():
    routes, placements = {}, {}
    for owner, manifest in installed().items():
        plan = manifest["system_services"].get("process_pool", {})
        for name, location in plan.get("services", {}).items():
            if name in placements:
                raise ValueError(f"重复的服务部署 {name}")
            placements[name] = location
        for location, surfaces in plan.get("exports", {}).items():
            for surface, entries in surfaces.items():
                for cid in entries:
                    if (catalog.service_owner(cid) or catalog.OWNERS.get(cid, owner)) != owner:
                        raise PermissionError(f"{owner} 无权导出 {cid}")
                    _add(routes, cid, surface, location, plan.get("interfaces", {}).get(cid))
        for name, spec in plan.get("components", {}).items():
            if name in placements:
                raise ValueError(f"重复的服务部署 {name}")
            placements[name] = spec["location"]
            for cid, contract in spec.get("exports", {}).items():
                if catalog.service_owner(cid) != name:
                    raise PermissionError(f"无效的插件服务 {cid}")
                _add(routes, cid, "ui", spec["location"], contract)
    return list(routes.values()), placements


def _add(routes, cid, surface, location, contract):
    if (cid, surface) in routes or location not in ("host", "worker"):
        raise ValueError(f"无效或重复的发布 {cid}")
    routes[cid, surface] = (cid, surface, location, contract)


def _missing(host):
    raise ConnectionError("提供者未连接")


class ProcessPool:
    """主机决定路由。两端使用同一个授权模型，在能力真正绑定时复核消费插件。"""

    def __init__(self, sock, *, post, worker=False, registry=None):
        self.registry = registry or CapabilityRegistry.get_instance()
        self.worker = worker
        self.post = post
        self.local = {}
        self.remote = set()
        self.placements = {}
        self.process = None
        self.stopped = threading.Event()
        self.channel = DuplexChannel(sock, self.receive, self._disconnect, post=post, limit=128 * 1024 * 1024)
        self.refs = References(self.channel)

    def install(self, routes, placements):
        if self.registry.process_pool is not None:
            raise RuntimeError("能力目录已安装")
        side = "worker" if self.worker else "host"
        self.placements = placements
        for cid, surface, location, contract in routes:
            if location == side:
                self.local[cid, surface] = contract
            else:
                self.remote.add((cid, surface))
        if self.registry is CapabilityRegistry.get_instance():
            for surface in sorted({s for _,s in self.remote}):
                if surface != "runtime":
                    ensure_registered(surface)
        self.registry.process_pool = self
        with self.registry.registration_batch() as batch:
            for cid,surface in self.remote:
                if (cid,surface) not in self.registry._entries:
                    batch.register(cid, _missing, surface=surface, owner=catalog.service_owner(cid) or catalog.OWNERS[cid])
        with self.registry._lock:
            self.registry._providers_changed({}, {surface for _, surface in self.remote})

    def owns_services(self, name):
        place = self.placements.get(name)
        return place is None or (place == "worker") == self.worker

    def imports(self, cid, surface):
        return (cid, surface) in self.remote

    def changed(self, changes):
        if not self.channel.closed.is_set():
            keys = [(cid, surface) for surface, ids in changes.items() for cid in ids if (cid, surface) in self.local]
            if keys:
                self.post(lambda: self._announce(keys))

    def _announce(self, keys):
        if not self.channel.closed.is_set():
            self.channel.send(op="publish", data=dict(entries=[
                (cid, side, (cid,side) in self.registry._entries) for cid,side in keys
            ]))

    def bind(self, owner, surface, cid, host, check):
        check()
        scope = getattr(host, "_window_id", "") or getattr(getattr(host, "_backend", None), "_window_id", "")
        result = self.channel.call("bind", owner=owner, surface=surface, cid=cid, scope=str(scope or ""))
        return self.refs.decode(result, check)

    def _export(self, owner, surface, cid, scope):
        if not owner or (cid, surface) not in self.local:
            raise PermissionError("未导出的能力")
        if surface == "runtime":
            ensure_runtime()
        else:
            ensure_registered(surface)
        reg = self.registry
        if owner in reg._service_disabled:
            raise PermissionError("消费插件已停用")
        host = SimpleNamespace(_window_id=scope) if scope else None
        options = {}
        if surface == "runtime":
            manifest = installed().get(owner)
            if not manifest or cid not in manifest["capabilities"]:
                raise PermissionError("未声明的服务")
            options["declared"] = {cid}
        pool = reg.build_pool(surface=surface, plugin=owner, host=host, **options)
        value = pool[cid]
        check = pool._access_check("", cid, pool._providers[cid])
        return self.refs.encode(value, check, result=self.local[cid,surface])

    def receive(self, op, **data):
        if op == "bind":
            return self._export(**data)
        if op == "invoke":
            return self.refs.execute(**data)
        if op == "drop":
            return self.refs.drop(**data)
        if op == "publish":
            for cid, surface, available in data["entries"]:
                if (cid, surface) not in self.remote:
                    raise PermissionError("无权更新能力")
                if available:
                    self.registry.register(cid, lambda host: _missing(host), surface=surface,
                                           owner=catalog.service_owner(cid) or catalog.OWNERS[cid])
                else:
                    self.registry.unregister(cid, surface=surface)
            return
        raise ValueError("未知能力操作")

    def _disconnect(self):
        self.refs.clear()
        self.stopped.set()

    def close(self):
        self.channel.close()
        self._disconnect()
        if self.process is not None:
            try:
                self.process.wait(4)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()

    def spawn(self, remote, entry, flag):
        """私有句柄只继承给指定子进程。握手时由协调端下发部署表。"""
        from .loaders._service_worker import encode, receive

        args = [sys.executable]
        if not getattr(sys, "frozen", False):
            args.append(str(root() / entry))
        args.append(flag)
        options = {}
        if os.name == "nt":
            info = subprocess.STARTUPINFO()
            info.lpAttributeList = {"handle_list": [remote.fileno()]}
            remote.set_inheritable(True)
            options["startupinfo"] = info
        else:
            options["pass_fds"] = (remote.fileno(),)
        env = dict(os.environ, DRIFOX_BACKEND_FD=str(remote.fileno()))
        with remote:
            self.process = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, **options)
        routes, placements = directory()
        self.install(routes, placements)
        sock = self.channel.socket
        sock.settimeout(45)
        sock.sendall(encode(dict(version=1, routes=routes, placements=placements)))
        ready = receive(sock)
        if ready != {"version":1,"pid":self.process.pid}:
            raise RuntimeError("执行进程握手失败")
        sock.settimeout(None)
        self.channel.start()

    def join(self, start):
        from .loaders._service_worker import encode, receive

        sock = self.channel.socket
        plan = receive(sock)
        if plan["version"] != 1:
            raise RuntimeError("能力协议版本不符")
        self.install(plan["routes"], plan["placements"])
        start()
        sock.sendall(encode(dict(version=1, pid=os.getpid())))
        self.channel.start()


def start_process(*, entry, flag, post):
    left,right = socket.socketpair()
    hub = ProcessPool(left, post=post)
    try:
        hub.spawn(right,entry,flag)
    except BaseException:
        right.close()
        hub.close()
        raise
    return hub
