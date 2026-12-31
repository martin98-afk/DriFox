# -*- coding: utf-8 -*-
"""MCP 测试服务端到端验收（M2，本任务唯一允许的 UI 测试，一次）。

链路：环境变量启动 dev 实例（隔离数据目录 + DRIFOX_UI_TEST_SERVER）→
tools/list → find 领 token → ui_inspect tree → click 无 token 拒 →
带 token 成功 → ui_screenshot → POST /shutdown 干净退出。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytestmark = [pytest.mark.ui]

_BASE = ""
# 测试服务只监听本机随机端口，避免系统代理转发本地测试请求和截图。
_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _rpc(method: str, params: dict | None = None, msg_id: int = 1, timeout: float = 15.0) -> dict:
    payload = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        payload["params"] = params
    req = urllib.request.Request(
        _BASE + "/",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with _LOCAL.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _call_tool(name: str, arguments: dict, msg_id: int = 1) -> dict:
    out = _rpc("tools/call", {"name": name, "arguments": arguments}, msg_id=msg_id)
    assert "error" not in out, f"{name} RPC error: {out}"
    content = out["result"]["content"][0]["text"]
    return json.loads(content)


def _wait_port(proc, port, timeout: float = 90.0) -> bool:
    deadline = time.monotonic() + timeout
    while proc.poll() is None and time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return True
        except OSError:
            time.sleep(1.0)
    return False


@pytest.fixture(scope="module")
def dev_instance(tmp_path_factory):
    """启动隔离数据目录的 dev 实例（UI 测试服务开启），yield 后收尾。"""
    global _BASE
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    _BASE = f"http://127.0.0.1:{port}"
    data_dir = tmp_path_factory.mktemp("drifox_mcp_e2e")
    env = dict(os.environ)
    env["DRIFOX_DATA_DIR"] = str(data_dir)
    env["DRIFOX_UI_TEST_SERVER"] = f"127.0.0.1:{port}"
    root = Path(__file__).resolve().parents[2]
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(root), env.get("PYTHONPATH"))))
    proc = subprocess.Popen(
        [sys.executable, "-m", "tests._desktop_isolation", str(root / "main.py")],
        cwd=data_dir,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert _wait_port(proc, port), "dev 实例未监听测试服务端口"
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def test_mcp_e2e_full_chain(dev_instance, tmp_path):
    # 1) initialize
    out = _rpc("initialize", {}, msg_id=1)
    assert out["result"]["serverInfo"]["name"] == "drifox-ui-test-server"

    # 2) tools/list：启用测试服务后的工具清单
    out = _rpc("tools/list", {}, msg_id=2)
    names = [t["name"] for t in out["result"]["tools"]]
    expected = {
        "ui_inspect",
        "ui_state",
        "ui_memory",
        "ui_click",
        "ui_type",
        "ui_scroll",
        "ui_wait",
        "ui_screenshot",
        "ui_session",
        "ui_send",
    }
    assert set(names) == expected, f"工具清单不符: {sorted(names)}"

    # 明确点击对话区的滚到底部按钮。按类取首个 QPushButton 会随构建
    # 顺序命中文件选择等模态操作，测试服务随即等待人工输入。
    selector = {"objectName": "scrollToBottomButton"}
    deadline = time.monotonic() + 15
    while True:
        found = _call_tool("ui_inspect", {"mode": "find", "selector": selector}, msg_id=3)
        if found.get("found") or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    assert found.get("found") and found["objectName"] == selector["objectName"], found
    token = found.get("confirm_token")
    assert token, found

    # 测试端口在首窗定时构造之前开始监听。用上面的按钮确认窗口已就绪，再读取控件树。
    tree_data = _call_tool("ui_inspect", {"mode": "tree", "depth": 2}, msg_id=4)
    assert tree_data.get("cls"), "tree 快照为空"

    denied = _call_tool("ui_click", selector, msg_id=5)
    assert denied.get("clicked") is False and denied.get("blocked_by") == "missing_token"
    clicked = _call_tool("ui_click", {**selector, "confirm_token": token}, msg_id=6)
    assert clicked.get("clicked") is True, clicked

    # 7) ui_screenshot：PNG 非空
    # 启动动画播放期间控件树和测试端口已经就绪，主窗在播放结束后才可见。
    deadline = time.monotonic() + 15
    msg_id = 7
    while True:
        shot = _call_tool("ui_screenshot", {"max_width": 960}, msg_id=msg_id)
        if shot.get("error") != "grab 失败或无可截图窗口" or time.monotonic() >= deadline:
            break
        msg_id += 1
        time.sleep(0.2)
    assert "path" in shot, shot
    png = Path(shot["path"])
    assert png.exists() and png.stat().st_size > 100
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    # 8) shutdown（fixture 收尾再做一次也无妨，幂等）
    with _LOCAL.open(_BASE + "/shutdown", data=b"", timeout=10):
        pass
