"""Fixed, process-local startup phases for the desktop shell.

This is not a Worker-side RPC: certificate setup, diagnostic sampling and crash
capture belong to the process whose resources they manage. The frontend
announces its milestones; foundation owns the diagnostics and file policy.
"""

from __future__ import annotations

import os
import sys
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
