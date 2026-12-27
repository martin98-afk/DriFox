"""已发现插件的进程内装卸回执。只保存组件名和诊断摘要，不持有入口、异常或宿主。"""

from threading import Lock
from weakref import ref


def gate_reason(plugin) -> str:
    if reason := getattr(plugin, "grant_reason", ""):
        return reason
    if plugin.manifest_pending:
        return "等待有效的插件清单"
    if not plugin.platform_compatible:
        return "当前平台不兼容"
    if not plugin.version_compatible:
        return plugin.version_reason or "宿主版本不兼容"
    if not plugin.api_compatible:
        return plugin.api_reason or "插件 API 版本不兼容"
    return plugin.deps_conflict_reason or plugin.plugin_deps_reason


class PluginRuntime:
    """同一来源重扫复用；切换来源、移除或重启不继承。每个组件只保留最后一次结果。"""

    def __init__(self):
        self._lock = Lock()
        self._transition = ""
        self._pending: dict[str, object] = {}
        self._results: dict[str, str] = {}
        self._issues: dict[str, str] = {}
        self._cleanup: dict[str, str] = {}
        self._process = None

    def observe_process(self, worker):
        with self._lock:
            self._process = ref(worker)

    def request(self, enabled: bool):
        """写入开关不等于已装卸，主线程完成分派或报告失败后才结束等待。"""
        with self._lock:
            self._transition = "loading" if enabled else "stopping"

    def observe(self, component: str):
        """启动时收编已有注册；迟到的扫描结果不能抹掉精确重载的失败回执。"""
        with self._lock:
            if component not in self._pending:
                self._results.setdefault(component, "active")

    def begin(self, component: str) -> object:
        with self._lock:
            token = self._pending[component] = object()
            return token

    def finish(self, component: str, token: object, ok: bool, *, error: str = "", retained: bool = False):
        with self._lock:
            # 回调可以重入同一个加载器，甚至导致插件被卸载。迟到的旧结果不能覆盖新一代。
            if self._pending.get(component) is not token:
                return
            self._pending.pop(component)
            if ok:
                self._results[component] = "active"
                self._cleanup.pop(component, None)
                self._issues.pop(component, None)
            else:
                self._results[component] = "retained" if retained else "failed"
                self._issues[component] = error or "组件加载失败"

    def issue(self, key: str, reason: str = ""):
        with self._lock:
            if key == "dispatch" or (key == "manifest" and reason):
                self._transition = ""
            if reason:
                self._issues[key] = reason
            else:
                self._issues.pop(key, None)

    def retire(self, component: str, error: str = ""):
        with self._lock:
            if component == "dispatch":
                self._transition = ""
            self._pending.pop(component, None)
            if component == "services":
                self._process = None
            self._results.pop(component, None)
            self._issues.pop(component, None)
            if error:
                self._cleanup[component] = error
            else:
                self._cleanup.pop(component, None)

    def reset(self, cleanup: dict[str, str] | None = None):
        with self._lock:
            self._transition = ""
            self._process = None
            self._pending.clear()
            self._issues.clear()
            self._results.clear()
            self._cleanup = dict(cleanup or {})

    def snapshot(self, plugin, enabled: bool, disabled: frozenset) -> dict:
        # 不查加载器、不启动 watcher，不把广播位或「声明了组件」当作注册成功。
        reason = gate_reason(plugin)
        wanted = {c for c, present in plugin.components.items() if present}
        eligible = {c for c in wanted if f"{plugin.name}:{c}" not in disabled}
        with self._lock:
            components = {
                c: ("loading" if c in self._pending else self._results.get(c, "unknown")) for c in sorted(eligible)
            }
            issues = {k: v for k, v in self._issues.items() if k in eligible or k in ("manifest", "dispatch")}
            cleanup = self._cleanup.copy()
            transition = self._transition
            worker = self._process() if self._process is not None else None
        process = {}
        component = "ui" if {"ui_process", "ui_worker"}.intersection(plugin.manifest) else "services"
        if worker is not None and component in components and ("service_process" in plugin.manifest or component == "ui"):
            status = worker.snapshot()
            if "dormant" in status:
                process = {"process": status}
            if status["pending"]:
                components[component] = "loading"
            elif status["error"]:
                components[component] = "retained" if status["ready"] else "failed"
                issues[component] = ("独立 UI 异常 " if component == "ui" else "独立服务异常 ") + status["error"]
        if not enabled or reason:
            inactive = "stopping" if transition == "stopping" else "stopped"
            components = dict.fromkeys(components, inactive if not enabled else "blocked")
            issues.clear()
        values = set(components.values())
        if cleanup:
            state = "cleanup_failed"
        elif not enabled:
            state = "stopping" if transition == "stopping" else "stopped"
        elif reason:
            state = "blocked"
        elif transition == "loading" or "loading" in values:
            state = "loading"
        elif issues:
            state = "degraded" if values & {"active", "retained"} else "failed"
        elif wanted and not eligible:
            state = "stopped"
            reason = "所有组件均已停用"
        elif "active" not in values:
            state = "discovered"
        else:
            state = "partial" if "unknown" in values else "active"
        components.update(dict.fromkeys(sorted(wanted - eligible), "disabled"))
        return {
            **process,
            "enabled": enabled,
            "state": state,
            "reason": reason if enabled else "",
            "components": components,
            "issues": {**issues, **cleanup},
        }
