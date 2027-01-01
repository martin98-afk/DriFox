"""消息卡插件与本地渲染测试夹具。"""

from importlib import import_module
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.fixture
def chromium_dom(tmp_path):
    """用隔离的浏览器配置渲染本地页面，返回已完成布局的 HTML。"""
    browser = shutil.which("chromium") or shutil.which("google-chrome")
    if not browser:
        candidates = [
            Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe",
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
        browser = next((str(p) for p in candidates if p.is_file()), None)
    if not browser:
        pytest.skip("需要无界面 Chromium 验证页面布局")

    def render(page: Path, *, virtual_ms: int = 0) -> bytes:
        flags = [
            "--headless",
            "--disable-gpu",
            "--disable-extensions",
            "--disable-background-networking",
            "--no-first-run",
        ]
        if sys.platform == "darwin":
            # 临时配置无需访问系统钥匙串。无桌面的会话中 Chrome 可能因此卡在退出阶段。
            flags.append("--use-mock-keychain")
        if virtual_ms:
            flags.append(f"--virtual-time-budget={virtual_ms}")
        output = subprocess.run(
            [browser, *flags, f"--user-data-dir={tmp_path / 'profile'}", "--dump-dom", page.as_uri()],
            capture_output=True,
            timeout=30,
        )
        if output.returncode:
            pytest.fail(f"Chromium 异常退出 ({output.returncode})\n{output.stderr[-1500:].decode(errors='replace')}")
        return output.stdout

    return render


@pytest.fixture
def runtime_footer(monkeypatch):
    from drifox_zero import sdk
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", reg)
    dispose = []

    class Pool(dict):
        on_dispose = dispose.append

    def mount(action, *, slot, entry_id, **kwargs):
        assert action == "register" and slot == "footer:stat"
        reg.register_footer_stat("runtime-insights", entry_id, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sdk, "pool_for", lambda **kwargs: Pool())
        import_module("plugins.runtime-insights.ui").register_ui({"ui.slots": mount})
    yield reg
    for close in dispose:
        close()
