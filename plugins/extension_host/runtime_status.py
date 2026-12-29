"""已发现插件的进程内装卸回执。只保存组件名和诊断摘要，不持有入口、异常或宿主。"""

from dataclasses import dataclass
from threading import Lock
from time import perf_counter_ns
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


@dataclass(frozen=True, slots=True)
class _Attempt:
    number: int
    started_ns: int


class PluginRuntime:
    """同一来源重扫复用；切换来源、移除或重启不继承。每个组件只保留最后一次结果。"""

    def __init__(self):
        self._lock = Lock()
        self._transition = ""
        self._pending: dict[str, _Attempt] = {}
        self._sequence = 0
        self._receipts: dict[str, dict] = {}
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
            self._sequence += 1
            token = self._pending[component] = _Attempt(self._sequence, perf_counter_ns())
            return token

    def finish(
        self, component: str, token: object, ok: bool, *,
        error: str = "", retained: bool = False, diagnostic: dict | None = None,
    ):
        with self._lock:
            # 回调可以重入同一个加载器，甚至导致插件被卸载。迟到的旧结果不能覆盖新一代。
            attempt = self._pending.get(component)
            if attempt is None or attempt is not token:
                return
            self._pending.pop(component)
            previous = self._receipts.get(component, {})
            active_attempt = attempt.number if ok else previous.get("active_attempt") if retained else None
            receipt = {
                "attempt": attempt.number,
                "active_attempt": active_attempt,
                "stage": "dispatch",
                "state": "active" if ok else "retained" if retained else "failed",
                "elapsed_ms": round((perf_counter_ns() - attempt.started_ns) / 1e6, 3),
            }
            if not ok:
                data = diagnostic if type(diagnostic) is dict else {}
                reason = data.get("reason")
                receipt["reason"] = reason if type(reason) is str and reason in (
                    "syntax", "exception", "unregistered", "loader_rejected"
                ) else "loader_rejected"
                if type(error) is str and len(error) <= 80 and error.isidentifier():
                    receipt["error_type"] = error
                # 仅接受固定诊断字段；异常正文、参数、绝对路径不进入进程级回执。
                file = data.get("file")
                if (
                    type(file) is str and file and len(file) <= 1024 and file.isprintable()
                    and not file.startswith("/") and ":" not in file and ".." not in file.split("/")
                    and "\\" not in file
                ):
                    line = data.get("line")
                    if type(line) is int and line > 0:
                        receipt.update(file=file, line=line)
                        column = data.get("column")
                        if type(column) is int and column > 0:
                            receipt["column"] = column
            self._receipts[component] = receipt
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
            self._receipts.pop(component, None)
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
            self._receipts.clear()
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
            receipts = {c: r.copy() for c, r in self._receipts.items() if c in eligible}
            for c, attempt in self._pending.items():
                if c in eligible:
                    receipts[c] = {
                        "attempt": attempt.number,
                        "active_attempt": receipts.get(c, {}).get("active_attempt"),
                        "stage": "dispatch",
                        "state": "loading",
                    }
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
            receipts.clear()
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
            "receipts": receipts,
            "issues": {**issues, **cleanup},
        }
