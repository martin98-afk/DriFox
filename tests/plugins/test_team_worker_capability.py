"""真实执行进程的团队只读句柄不因前端作用域退出而泄露权限。"""

import os
import subprocess
import sys
from pathlib import Path


def _run():
    from drifox_zero import configure, sdk

    configure(Path.cwd(), mode="desktop")
    from drifox_zero.application import _resolve
    from drifox_zero.capabilities.bootstrap import ensure_registered, ensure_runtime
    from drifox_zero.capabilities.pool import CapabilityDenied
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.process_pool import start_process
    from plugins.backend_host.dependencies import bind_desktop, dispatch
    from plugins.qt_frontend.dispatch import install_dispatcher
    from PyQt5.QtWidgets import QApplication

    app = QApplication([])
    assert app.platformName() == "offscreen"
    install_dispatcher()
    bind_desktop()
    ensure_runtime()
    hub = start_process(entry="main.py", flag="--backend-worker", post=dispatch.post, parallel=True)
    try:
        assert dispatch.wait_for(lambda: hub.ready or hub.stopped.is_set(), 25000) and hub.ready
        assert os.getpid() != hub.process.pid
        ensure_registered("ui")
        registry = CapabilityRegistry.get_instance()
        # 已声明的前端内部服务用于建立独立测试成员，不能由 team-board 获取。
        manager = _resolve("service.tool_service:teams", "qt_frontend")()
        sid = "sdk-worker-only-member"
        assert manager.join_team(sid, "audit", run_id="sdk-audit") is not False
        from plugins.tool_backend.team.team_manager import TeamManager

        assert TeamManager._instance is None
        root = registry.build_pool(surface="ui", host=None, plugin="team-board", declared={"team.read"})
        scope = root.branch("team.read")
        factory = scope["team.read"]
        facet = factory()
        saved = facet.get_members
        records = saved(run_id="sdk-audit")
        assert any(row["window_id"] == sid for row in records), records
        assert TeamManager._instance is None
        assert "team.manage" not in scope and "team.send" not in scope
        assert not hasattr(facet, "join_team") and "join_team" not in dir(facet)
        assert "TeamManager" not in sdk.__all__
        scope.close()
        for action in (saved, factory):
            try:
                action()
            except CapabilityDenied:
                pass
            else:
                raise AssertionError("已释放作用域的旧团队数据句柄未被撤销")
        fresh = root.branch("team.read")
        assert fresh["team.read"]().get_members(run_id="sdk-audit") == records
        fresh.close()
        assert TeamManager._instance is None
        manager.leave_team(sid)
    finally:
        hub.close()


def test_team_worker_read_scope(tmp_path):
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "DRIFOX_DATA_DIR": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"}
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    completed = subprocess.run([sys.executable, __file__], cwd=root, env=env, timeout=60, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stdout + completed.stderr


if __name__ == "__main__":
    _run()
