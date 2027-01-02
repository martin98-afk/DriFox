"""Fixed, process-local startup phases for the desktop shell.

This is not a Worker-side RPC: certificate setup, diagnostic sampling and crash
capture belong to the process whose resources they manage. The frontend
announces its milestones; foundation owns the diagnostics and file policy.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback


def prepare_transport() -> None:
    """Set the existing CA fallback before the shell imports networking code."""
    try:
        from .ca_bundle import ensure_ca_bundle

        ensure_ca_bundle()
    except Exception:
        pass  # transport and its diagnostics cannot prevent startup


def install_native_crash_capture() -> None:
    """Install the platform-specific capture in this process only."""
    if os.name != "nt" or sys.platform != "win32":
        return
    try:
        from . import veh_minidump

        veh_minidump.install()
    except Exception:
        pass


def start_memory_sampling() -> None:
    """Honor the existing performance-probe gate before other diagnostics."""
    try:
        from ..infra.telemetry.perf_probe import start_mem_sampler

        start_mem_sampler()
    except Exception:
        pass


def start_runtime_tracing() -> None:
    """Apply both diagnostic gates independently; one failure cannot suppress the other."""
    try:
        from ..infra.telemetry.startup import start_thread_dumper

        start_thread_dumper()
    except Exception:
        pass
    try:
        from ..infra.telemetry.startup import start_gc_tracer

        start_gc_tracer()
    except Exception:
        pass


def start_pressure_monitor() -> None:
    """Use the foundation-owned diagnostics policy to choose the sampling interval."""
    from ..infra.rss_sampler import rss_sampler
    from ..infra.telemetry.perf_jsonl import env_flag

    diagnostics = env_flag("DRIFOX_HANDLE_TRACE") or env_flag("DRIFOX_GOVERNOR_TRACE")
    rss_sampler.ensure_started(interval_s=3 if diagnostics else 15)


def startup_milestone(label: str, elapsed_ms: float, *, important: bool = False) -> str:
    """Record one startup span and return the same line for the early stderr channel."""
    from loguru import logger

    message = f"[StartupMark] {label} 耗时 {elapsed_ms:.0f}ms"
    try:
        from . import _startup_probe

        if _startup_probe.trace_enabled():
            message += f" fp={_startup_probe.footprint_mb():.0f}MB"
    except Exception:
        pass
    if important:
        logger.info(message)
    else:
        logger.debug(message)
    try:
        from ..infra.telemetry.perf_probe import record_span

        record_span(f"startup.{label}", elapsed_ms)
    except Exception:
        pass
    return message


def prepare_log_files(*, mem_diag_enabled: bool = False) -> None:
    """Initialize process logs at the authoritative data path and preserve failure evidence.

    Callers never choose a path. Diagnostic setup failure cannot block the shell,
    but must remain visible even before the normal logger is ready.
    """
    try:
        from ..infra.logging_setup import setup_logging
        from .app_paths import get_app_data_dir

        setup_logging(get_app_data_dir() / "logs", mem_diag_enabled=mem_diag_enabled)
    except Exception:
        tb = traceback.format_exc()
        try:
            sys.stderr.write(f"[EarlyForensics] setup_logging 失败:\n{tb}\n")
            sys.stderr.flush()
        except Exception:
            pass
        try:
            from .app_paths import get_app_data_dir

            diag = get_app_data_dir() / "logs" / "logging_setup_failed.log"
            diag.parent.mkdir(parents=True, exist_ok=True)
            with diag.open("a", encoding="utf-8") as fh:
                fh.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n{tb}")
        except Exception:
            pass


# Login registration is a process-wide preference; multiple Qt settings cards
# must not race or enter a second native consent dialog.
_login_preference_lock = threading.Lock()


def handle_login_startup_helper():
    """Handle only the existing process-argument helper, before Qt initialization."""
    from .startup_manager import maybe_handle_startup_helper

    return maybe_handle_startup_helper(sys.argv[1:])


def reconcile_login_startup() -> None:
    """Read the device's login entry on startup; this never requests elevation."""
    from .startup_manager import sync_auto_start_from_config

    sync_auto_start_from_config()


def apply_login_startup_preference(enabled: bool) -> bool:
    """Apply an explicit user's preference; confirm native state, report cancellation.

    No implicit registry writes or fallback commands. The native manager still
    owns any required consent. A false result means no configuration commit.
    """
    from . import startup_manager as manager

    if not isinstance(enabled, bool):
        raise ValueError("Invalid login startup preference")
    if not _login_preference_lock.acquire(blocking=False):
        return False
    try:
        expected = manager.build_startup_command() if enabled else None
        if manager.get_registered_command() == expected:
            return True
        try:
            manager.request_auto_start_update(enabled)
        except manager.AutoStartCancelled:
            return False
        if manager.get_registered_command() != expected:
            raise RuntimeError("未能确认开机自启状态，请检查系统启动项。")
        return True
    finally:
        _login_preference_lock.release()


def renderer_pressure_high() -> bool:
    """Use one cached system sample and the existing process memory soft gates.

    This is only a pressure decision; the frontend decides which offscreen
    rendered widgets are safe to release. It never terminates processes.
    """
    from ..infra.rss_sampler import rss_sampler

    main_mb, web_mb = rss_sampler.cached_pressure_totals()
    return not (main_mb < 1200 and web_mb < 800)


def watchdog_block_metrics_enabled() -> bool:
    from ..infra.telemetry.perf_jsonl import env_flag

    return env_flag("DRIFOX_WATCHDOG_JSONL")


def watchdog_latency_metrics_enabled() -> bool:
    from ..infra.telemetry.perf_jsonl import env_flag

    return env_flag("DRIFOX_EL_METRICS")


def record_watchdog_block(gap_ms: float, threshold_ms: int, bare: bool, other_threads: int) -> None:
    """Record only the fixed watchdog event, never a caller-selected event or path."""
    from ..infra.telemetry.perf_jsonl import append_event

    append_event("watchdog_block", round(gap_ms, 1), {
        "threshold_ms": threshold_ms, "bare": bare, "other_threads": other_threads,
    })


def record_watchdog_latency(samples: list, bare_count: int, total_reports: int) -> None:
    """Project raw local heartbeat samples to the structured diagnostic summary."""
    from ..infra.telemetry.perf_jsonl import append_event

    if not samples:
        return
    ordered = sorted(samples)

    def percentile(q):
        k = (len(ordered) - 1) * q
        lo = int(k)
        hi = min(lo + 1, len(ordered) - 1)
        return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo), 1)

    p95 = percentile(0.95)
    ratio = round(bare_count / total_reports, 4) if total_reports else 0.0
    append_event("el_latency", p95, {
        "p50": percentile(0.50), "p95": p95, "p99": percentile(0.99),
        "max": round(ordered[-1], 1), "samples": len(ordered), "bare_ratio": ratio,
    })


def renderer_probe_enabled() -> bool:
    from ..infra.telemetry.perf_jsonl import env_flag

    return env_flag("DRIFOX_RENDER_PROBE")


_renderer_terminated_count = 0


def record_renderer_terminated(status: int, exit_code: int, pid: int) -> None:
    """Record a renderer observation, not a process-control request."""
    from ..infra.telemetry.perf_jsonl import append_event

    global _renderer_terminated_count
    _renderer_terminated_count += 1
    append_event("renderer_terminated", _renderer_terminated_count, {
        "status": status, "exit_code": exit_code, "pid": pid,
    })


def record_renderer_pid_change(old_pid: int, new_pid: int) -> None:
    """Only a genuine change between known process IDs is diagnostic evidence."""
    from ..infra.telemetry.perf_jsonl import append_event

    if new_pid and old_pid and new_pid != old_pid:
        append_event("renderer_pid_drift", new_pid, {"old": old_pid})


def startup_mode_v1() -> dict:
    from .safe_mode import is_safe_mode

    return {"version": 1, "mode": "safe" if is_safe_mode() else "normal"}


def restart_arguments_v1(args: list[str], mode: str = "keep", *, extra=(), drop=()) -> dict:
    """Pure local host policy. Never return the process environment or inspect caller credentials."""
    from .safe_mode import SAFE_MODE_FLAG

    if mode not in ("safe", "normal", "keep"):
        raise ValueError("Invalid restart mode")
    once = ("--configure-auto-start=", "--startup-error-file=")
    remove = set(drop)
    if mode != "keep":
        remove.add(SAFE_MODE_FLAG)
    result = [arg for arg in args if arg not in remove and not arg.startswith(once)]
    for arg in extra:
        if arg not in result and not arg.startswith(once) and (mode == "keep" or arg != SAFE_MODE_FLAG):
            result.append(arg)
    if mode == "safe":
        result.append(SAFE_MODE_FLAG)
    return {"version": 1, "arguments": result}


def system_preferences_v1() -> dict:
    """Cheap availability query. Never probe a drive or invoke a helper here."""
    return {
        "version": 1,
        "login_supported": sys.platform in ("win32", "darwin", "linux"),
        "workspace_editable": not bool(os.environ.get("DRIFOX_DATA_DIR")),
    }


def workspace_preference_v1() -> dict:
    from .app_paths import get_default_workspaces_dir
    from .config import Settings

    override = Settings.get_instance().default_workspaces_dir.value
    return {**system_preferences_v1(), "path": str(get_default_workspaces_dir(override))}


def save_workspace_preference_v1(folder: str) -> dict:
    """Only an explicit reset or absolute picker path. Never grant a project access here."""
    from .config import Settings

    if not system_preferences_v1()["workspace_editable"]:
        return {"version": 1, "status": "isolated"}
    if not isinstance(folder, str) or "\x00" in folder or (folder and not os.path.isabs(folder)):
        raise ValueError("无效的项目目录")
    cfg = Settings.get_instance()
    item = cfg.default_workspaces_dir
    old = item.value
    try:
        cfg.set(item, folder, save=True)
    except Exception:
        item.value = old
        raise
    return {"version": 1, "status": "saved"}


_login_pending = threading.Lock()


def request_login_startup_v1(enabled: bool, notify) -> dict:
    """One explicit intent at a time across windows, including the owner-thread commit."""
    from ..infra.dispatch import Worker, post
    from .config import Settings

    if type(enabled) is not bool or not callable(notify):
        raise ValueError("Invalid login startup request")
    cfg = Settings.get_instance()
    if not system_preferences_v1()["login_supported"]:
        return {"version": 1, "status": "unsupported", "enabled": False}
    if not _login_pending.acquire(blocking=False):
        return {"version": 1, "status": "busy", "enabled": bool(cfg.auto_start.value)}

    def finish(status, message):
        try:
            if status == "applied":
                cfg.set(cfg.auto_start, enabled, save=True)
        except Exception as exc:
            status, message = "save_failed", str(exc)
        finally:
            _login_pending.release()
        notify({"version": 1, "status": status, "enabled": bool(cfg.auto_start.value), "message": message})

    class LoginChange(Worker):
        def run(self):
            try:
                status = "applied" if apply_login_startup_preference(enabled) else "cancelled"
                message = ""
            except Exception as exc:
                status, message = "failed", str(exc)
            post(lambda: finish(status, message))

    try:
        LoginChange().start()
    except Exception:
        _login_pending.release()
        raise
    return {"version": 1, "status": "pending"}
