"""Foundation's process-local lifecycle owns startup policy, not the Qt shell."""

import ast
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from plugins.foundation.utils import desktop_process as process

ROOT = Path(__file__).resolve().parents[2]


def test_prepare_transport_is_nonblocking_on_failure(monkeypatch):
    from plugins.foundation.utils import ca_bundle

    ensure = Mock(side_effect=RuntimeError("fixture"))
    monkeypatch.setattr(ca_bundle, "ensure_ca_bundle", ensure)
    process.prepare_transport()
    ensure.assert_called_once_with()


def test_diagnostic_gates_remain_independent(monkeypatch):
    from plugins.foundation.infra.telemetry import perf_probe, startup

    memory = Mock(side_effect=RuntimeError("fixture"))
    threads = Mock(side_effect=RuntimeError("fixture"))
    gc = Mock()
    monkeypatch.setattr(perf_probe, "start_mem_sampler", memory)
    monkeypatch.setattr(startup, "start_thread_dumper", threads)
    monkeypatch.setattr(startup, "start_gc_tracer", gc)
    process.start_memory_sampling()
    process.start_runtime_tracing()
    memory.assert_called_once_with()
    threads.assert_called_once_with()
    gc.assert_called_once_with()


@pytest.mark.parametrize("enabled, interval", [([], 15), (["DRIFOX_HANDLE_TRACE"], 3), (["DRIFOX_GOVERNOR_TRACE"], 3)])
def test_pressure_interval_policy(monkeypatch, enabled, interval):
    from plugins.foundation.infra import rss_sampler
    from plugins.foundation.infra.telemetry import perf_jsonl

    start = Mock()
    monkeypatch.setattr(perf_jsonl, "env_flag", lambda name: name in enabled)
    monkeypatch.setattr(rss_sampler.rss_sampler, "ensure_started", start)
    process.start_pressure_monitor()
    start.assert_called_once_with(interval_s=interval)


def test_milestone_records_original_span_and_line(monkeypatch):
    from plugins.foundation.infra.telemetry import perf_probe
    from plugins.foundation.utils import _startup_probe

    record = Mock()
    monkeypatch.setattr(perf_probe, "record_span", record)
    monkeypatch.setattr(_startup_probe, "trace_enabled", lambda: True)
    monkeypatch.setattr(_startup_probe, "footprint_mb", lambda: 23.8)
    assert process.startup_milestone("fixture", 12.2, important=True) == "[StartupMark] fixture 耗时 12ms fp=24MB"
    record.assert_called_once_with("startup.fixture", 12.2)
    monkeypatch.setattr(_startup_probe, "trace_enabled", lambda: False)
    record.side_effect = RuntimeError("fixture")
    assert process.startup_milestone("next", 3.0) == "[StartupMark] next 耗时 3ms"


def test_log_path_owned_by_foundation_and_failure_recorded(monkeypatch, tmp_path, capsys):
    from plugins.foundation.infra import logging_setup
    from plugins.foundation.utils import app_paths

    setup = Mock()
    monkeypatch.setattr(app_paths, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(logging_setup, "setup_logging", setup)
    process.prepare_log_files(mem_diag_enabled=True)
    setup.assert_called_once_with(tmp_path / "logs", mem_diag_enabled=True)
    setup.side_effect = RuntimeError("fixture log failure")
    process.prepare_log_files()
    assert "fixture log failure" in capsys.readouterr().err
    assert "fixture log failure" in (tmp_path / "logs/logging_setup_failed.log").read_text("utf-8")


def test_actual_frontend_runtime_service_routes_to_authority(monkeypatch):
    from plugins.qt_frontend.dependencies import desktop_process

    # The actual link must resolve the fixed backend method, not a generic facade.
    start = Mock()
    monkeypatch.setattr(process, "start_pressure_monitor", start)
    desktop_process.start_pressure_monitor()
    start.assert_called_once_with()
    with pytest.raises((AttributeError, LookupError, ValueError, PermissionError)):
        desktop_process._implementation_not_exported()


def test_retired_frontend_grants_and_direct_callers_are_absent():
    frontend = ROOT / "plugins/qt_frontend"
    retired = {"ca_bundle", "logging_setup", "memory_governor", "perf_probe", "startup", "veh_minidump"}
    manifest = json.loads((frontend / ".drifox-plugin/plugin.json").read_bytes())
    assert not {f"service.foundation:{name}" for name in retired} & set(manifest["capabilities"])
    assert "service.foundation:desktop_process" in manifest["capabilities"]
    tree = ast.parse((frontend / "desktop.py").read_bytes())
    retired_bindings = {"ca_bundle", "logging_setup", "heap", "perf_probe", "base_startup", "veh_minidump"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("dependencies"):
            assert not {a.name for a in node.names} & retired_bindings
    assert "desktop_process" in {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
