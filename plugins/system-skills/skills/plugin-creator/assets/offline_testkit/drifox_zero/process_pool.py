"""一个分发目录只有一份跨进程能力目录。执行端仅接受目录中归本端的发布。"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import weakref
from uuid import uuid4
from types import SimpleNamespace

from .capabilities import catalog
from .capabilities.bootstrap import ensure_registered, ensure_runtime
from .capabilities.references import References
from .capabilities.registry import CapabilityRegistry
from .distribution import installed, root
from .duplex import DuplexChannel
from .loaders._source_file import read_source


def directory():
    routes, placements = {}, {}
    for owner, manifest in installed().items():
        plan = manifest["system_services"].get("process_pool", {})
        for location, surfaces in plan.get("exports", {}).items():
            for surface, entries in surfaces.items():
                for cid in entries:
                    if (catalog.service_owner(cid) or catalog.OWNERS.get(cid, owner)) != owner:
                        raise PermissionError(f"{owner} 无权导出 {cid}")
                    _add(routes, cid, surface, location, plan.get("interfaces", {}).get(cid))
    # 只有原始分发目录能决定部署。用户目录中的覆盖副本不能扩大进程暴露面。
    base = (root() / "plugins").resolve()
    for path in base.glob("*/.drifox-plugin/plugin.json"):
        if path.resolve() != path or not path.is_file():
            continue
        name = path.parents[1].name
        try:
            manifest = json.loads(read_source(path, 256 * 1024 + 1))
        except ValueError, OSError:
            continue
        if not isinstance(manifest, dict) or manifest.get("name") != name:
            continue
        if not (spec := manifest.get("service_placement")):
            continue
        if spec["location"] not in ("host", "worker"):
            raise ValueError(f"无效的服务部署 {name}")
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


class ProcessPool:
    """主机决定路由。两端使用同一个授权模型，在能力真正绑定时复核消费插件。"""

    def __init__(self, sock, *, post, worker=False, registry=None, describe=lambda host: None):
        self.describe = describe
        self.registry = registry or CapabilityRegistry.get_instance()
        self.worker = worker
        self.post = post
        self.leases = {}
        self._peer = uuid4().hex
        self.local = {}
        self.remote = set()
        self.placements = {}
        self.process = None
        self._startup = None
        self.stopped = threading.Event()
        self.ready = False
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
            for surface in sorted({s for _, s in self.remote.union(self.local)}):
                if surface != "runtime":
                    ensure_registered(surface)
        with self.registry._lock:
            self.registry.process_pool = self
            for group in self.registry._service_batches.values():
                for key in group.entries.keys() & self.remote:
                    del group.entries[key]
        for cid, surface in self.remote:
            if (cid, surface) in self.registry._entries:
                self.registry.unregister(cid, surface=surface)

    def available(self):
        return [key for key in self.local if key in self.registry._entries]

    def _index(self, available):
        self.receive("publish", entries=[(cid, side, True) for cid, side in available])

    def owns_services(self, name):
        place = self.placements.get(name)
        return place is None or (place == "worker") == self.worker

    def manages(self, cid, surface):
        return (cid, surface) in self.remote or (cid, surface) in self.local

    def imports(self, cid, surface):
        return (cid, surface) in self.remote

    def changed(self, changes):
        if self.ready and not self.channel.closed.is_set():
            keys = [(cid, surface) for surface, ids in changes.items() for cid in ids if (cid, surface) in self.local]
            if keys:
                self.post(lambda: self._announce(keys))

    def _announce(self, keys):
        if not self.channel.closed.is_set():
            self.channel.send(
                op="publish",
                data=dict(entries=[(cid, side, (cid, side) in self.registry._entries) for cid, side in keys]),
            )

    def _provider(self, cid):
        def provide(host, ctx):
            if not ctx.plugin or ctx.scope is None or ctx.check_access is None:
                raise PermissionError("跨进程能力需要明确的消费插件和作用域")
            return self.bind(ctx.plugin, ctx.surface, cid, host, ctx.scope, ctx.check_access)

        return provide

    def bind(self, owner, surface, cid, host, lifetime, check):
        check()
        lease = uuid4().hex
        context = self.describe(host) if host is not None else None
        guard = weakref.ref(check)

        def release():
            if current := guard():
                self.refs.discard(current)
            if not self.channel.closed.is_set():
                try:
                    self.channel.send(op="retire", data={"lease": lease})
                except OSError:
                    pass

        try:
            result = self.channel.call(
                "bind",
                owner=owner,
                surface=surface,
                cid=cid,
                context=context,
                lease=lease,
                generation=lifetime.generation,
            )
            check()
            value = self.refs.decode(result, check)
            # 收到绑定回复后再登记撤销，避免消费方并发退出时 retire 先于 bind 到达。
            dispose = lifetime.on_dispose(release)
        except BaseException:
            release()
            raise
        # 临时池取出的最后一个操作释放时，同步撤回对端作用域。
        weakref.finalize(check, dispose)
        return value

    def _retire(self, lease):
        if pair := self.leases.pop(lease, None):
            pool, check = pair
            self.refs.discard(check)
            pool.close()

    def _export(self, owner, surface, cid, context, lease, generation=None):
        if not owner or (cid, surface) not in self.local or not lease or lease in self.leases:
            raise PermissionError("未导出的能力")
        if self.registry is CapabilityRegistry.get_instance():
            if surface == "runtime":
                ensure_runtime()
            else:
                ensure_registered(surface)
        reg = self.registry
        if owner in reg._service_disabled:
            raise PermissionError("消费插件已停用")
        host = SimpleNamespace(**context) if context else None
        options = {}
        if surface == "runtime":
            manifest = installed().get(owner)
            if not manifest or cid not in manifest["capabilities"]:
                raise PermissionError("未声明的服务")
            options["declared"] = {cid}
        caller = reg.build_pool(surface=surface, plugin=owner, host=host, **options)
        pool = caller.branch(cid)
        try:
            # 同一消费作用域的多个能力可以关联业务状态。每个能力仍有独立授权和撤销句柄。
            if type(generation) is int:
                pool._scope.resource_identity = (self._peer, owner, surface, caller._scope.generation, generation)
            value = pool[cid]
            check = pool._access_check("", cid, pool._providers[cid])
            setattr(check, "scope", pool._scope)
            result = self.refs.encode(value, check, result=self.local[cid, surface])
        except BaseException:
            pool.close()
            raise
        self.leases[lease] = pool, check
        # 提供方可在绑定过程中重入并关闭通道。断开回调可能已经清理过旧租约。
        if self.channel.closed.is_set():
            self._retire(lease)
            raise ConnectionError("进程连接已断开")
        return result

    def receive(self, op, **data):
        if op == "start" and self.worker and self._startup is not None:
            start, self._startup = self._startup, None
            start()
            self.ready = not self.channel.closed.is_set()
            return self.available()
        if op == "bind":
            return self._export(**data)
        if op == "invoke":
            return self.refs.execute(**data)
        if op == "retire":
            return self._retire(data["lease"])
        if op == "drop":
            return self.refs.drop(**data)
        if op == "publish":
            for cid, surface, available in data["entries"]:
                if (cid, surface) not in self.remote:
                    raise PermissionError("无权更新能力")
                if available:
                    self.registry.register(
                        cid,
                        self._provider(cid),
                        surface=surface,
                        owner=catalog.service_owner(cid) or catalog.OWNERS[cid],
                    )
                else:
                    self.registry.unregister(cid, surface=surface)
            return
        raise ValueError("未知能力操作")

    def _disconnect(self):
        if self.stopped.is_set():
            return
        self.stopped.set()
        self.ready = False
        self._startup = None
        for lease in tuple(self.leases):
            self._retire(lease)
        self.refs.clear()
        if self.registry.process_pool is self:
            for cid, surface in tuple(self.remote):
                self.registry.unregister(cid, surface=surface)
            self.registry.process_pool = None

    def close(self):
        self.channel.close()
        self.channel.join()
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

    def spawn(self, remote, entry, flag, *, parallel=False):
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
        env = dict(os.environ, ZERO_PROCESS_FD=str(remote.fileno()))
        with remote:
            self.process = subprocess.Popen(
                args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, **options
            )
        routes, placements = directory()
        self.install(routes, placements)
        sock = self.channel.socket
        sock.settimeout(45)
        sock.sendall(encode(dict(version=1, routes=routes, placements=placements, available=self.available())))
        ready = receive(sock)
        if ready.get("version") != 1 or ready.get("pid") != self.process.pid:
            raise RuntimeError("执行进程握手失败")
        sock.settimeout(None)
        # 先接通双向调用，再启动插件。注册函数可在启动期间绑定主机已发布的能力。
        self.channel.start()
        if not parallel:
            self._index(self.channel.call("start", timeout=45))
            self.ready = True
            return
        initial = set(map(tuple, ready["available"]))

        def started(reply):
            if self.stopped.is_set():
                return
            try:
                now = set(map(tuple, reply.result()))
                self._index(now - initial)
                self.receive("publish", entries=[(*key, False) for key in initial - now])
                self.ready = True
            except Exception:
                self.close()
                raise

        # 首次绑定排在启动命令之后。窗口外壳可以在执行端准备服务的同时启动。
        self.channel.submit("start", started, timeout=45)
        self._index(initial)

    def join(self, start):
        from .loaders._service_worker import encode, receive

        sock = self.channel.socket
        plan = receive(sock)
        if plan["version"] != 1:
            raise RuntimeError("能力协议版本不符")
        self.install(plan["routes"], plan["placements"])
        self._index(plan["available"])
        self._startup = start
        sock.sendall(encode(dict(version=1, pid=os.getpid(), available=self.available())))
        self.channel.start()


def start_process(*, entry, flag, post, describe=lambda host: None, parallel=False):
    left, right = socket.socketpair()
    hub = ProcessPool(left, post=post, describe=describe)
    try:
        hub.spawn(right, entry, flag, parallel=parallel)
    except BaseException:
        right.close()
        hub.close()
        raise
    return hub
