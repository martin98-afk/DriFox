# -*- coding: utf-8 -*-
"""[T22/T17-2] 回归：_ensure_plugin_tools_loaded 失败不置位 + 60s 节流重试。

原实现 try 前置位：首次加载失败后进程内永不重试，工具永久缺失。
新契约：成功才置位；失败记时间戳，60s 内重试被节流，过期后放行。
"""

import pytest

import plugins.tool_backend.toolkit as tools_pkg


@pytest.fixture
def cold_load(monkeypatch):
    from plugins.tool_backend.loaders import plugin_tool_loader as loader

    monkeypatch.setattr(tools_pkg, "_plugin_tools_loaded", False)
    monkeypatch.setattr(tools_pkg, "_plugin_tools_last_fail_ts", 0.0)
    monkeypatch.setattr(tools_pkg, "_startup_scan", None)
    monkeypatch.setattr(loader, "ensure_plugin_tool_watcher", lambda: None)
    return loader


@pytest.fixture
def registration(cold_load, monkeypatch):
    events = []

    def scan(loaded, *args):
        events.append("scan")
        yield

    monkeypatch.setattr(cold_load, "_load_steps", scan)
    monkeypatch.setattr(cold_load, "ensure_plugin_tool_watcher", lambda: events.append("watch"))
    return events


def test_success_sets_flag_and_idempotent(registration):
    tools_pkg._ensure_plugin_tools_loaded()
    assert tools_pkg.plugin_tools_ready()
    tools_pkg._ensure_plugin_tools_loaded()
    assert registration == ["scan", "watch"]


@pytest.mark.parametrize("failure", ["scan", "watch"])
def test_failed_registration_is_throttled_then_retried(cold_load, registration, monkeypatch, failure):
    def fail(*args):
        registration.append("failed")
        raise RuntimeError("plugin file locked")

    monkeypatch.setattr(tools_pkg.time, "monotonic", lambda: 1000.0)
    with monkeypatch.context() as broken:
        broken.setattr(cold_load, "_load_steps" if failure == "scan" else "ensure_plugin_tool_watcher", fail)
        tools_pkg._ensure_plugin_tools_loaded()
        assert tools_pkg._plugin_tools_loaded is False
        assert tools_pkg._plugin_tools_last_fail_ts == 1000.0
        assert tools_pkg._startup_scan is None
        assert registration == (["failed"] if failure == "scan" else ["scan", "failed"])

    registration.clear()
    monkeypatch.setattr(tools_pkg.time, "monotonic", lambda: 1059.9)
    tools_pkg._ensure_plugin_tools_loaded()
    assert not list(tools_pkg.startup_tool_steps())
    assert registration == []
    monkeypatch.setattr(tools_pkg.time, "monotonic", lambda: 1060.0)
    tools_pkg._ensure_plugin_tools_loaded()
    assert tools_pkg._plugin_tools_loaded is True
    tools_pkg._ensure_plugin_tools_loaded()
    assert registration == ["scan", "watch"]


def test_sync_load_does_not_repeat_registration_on_reentry(cold_load, monkeypatch):
    seen = []

    def scan(loaded, *args):
        seen.append("enter")
        if len(seen) == 1:
            tools_pkg._ensure_plugin_tools_loaded()
        yield
        seen.append("leave")

    monkeypatch.setattr(cold_load, "_load_steps", scan)
    tools_pkg._ensure_plugin_tools_loaded()
    assert seen == ["enter", "leave"]
    assert tools_pkg.plugin_tools_ready()


def test_startup_and_sync_callers_finish_one_scan(cold_load, monkeypatch):
    seen = []

    def scan(loaded, *args):
        for step in (1, 2, 3):
            seen.append(step)
            yield

    monkeypatch.setattr(cold_load, "_load_steps", scan)
    monkeypatch.setattr(cold_load, "ensure_plugin_tool_watcher", lambda: seen.append("watch"))
    startup = tools_pkg.startup_tool_steps()
    next(startup)
    assert seen == [1]
    tools_pkg._ensure_plugin_tools_loaded()
    assert seen == [1, 2, 3, "watch"]
    assert list(startup) == [] and list(tools_pkg.startup_tool_steps()) == []


def test_two_cold_callers_share_the_registration(cold_load, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event

    started = Barrier(2)
    duplicate = Event()
    calls = []

    def scan(loaded, *args):
        calls.append("scan")
        if len(calls) == 1:
            started.wait(timeout=3)
            duplicate.wait(timeout=0.1)
        else:
            duplicate.set()
        yield

    monkeypatch.setattr(cold_load, "_load_steps", scan)
    with ThreadPoolExecutor(1) as executor:
        first = executor.submit(tools_pkg._ensure_plugin_tools_loaded)
        started.wait(timeout=3)
        tools_pkg._ensure_plugin_tools_loaded()
        first.result(timeout=3)
    assert calls == ["scan"]
    assert tools_pkg.plugin_tools_ready()
