"""真实窗口中的公开绘制示例。只用隔离会话和合成消息。"""

import runpy
from pathlib import Path

import pytest

from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session

pytestmark = pytest.mark.ui


def test_surface_examples_on_native_chat(ui_app, qtbot, tmp_path):
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry

    ensure_registered("ui")
    caps = CapabilityRegistry.get_instance()
    chat = ui_app["chat_window"]
    window = ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    root = Path(__file__).resolve().parents[2] / "plugins/system-skills/skills/ui-plugin-creator"
    name = "surface-example"
    pool = caps.build_pool(surface="ui", plugin=name, host=None, declared={"ui.surfaces"})
    ui = pool["ui.surfaces"]
    try:
        runpy.run_path(str(root / "assets/starter_surface.py"))["register_ui"](pool)

        def counts():
            return {r["entry_id"]: r["matched"] for r in ui("stats")}

        qtbot.waitUntil(lambda: counts() == {"edge": 1, "rings": 1}, timeout=5000)
        assert ui("snapshot", target="chat")[0]["welcome"]
        assert ui("unregister", entry_id="edge")
        sample = (root / "references/surfaces.md").read_text(encoding="utf-8").split("```python\n")[-1].split("```")[0]
        scope = {}
        exec(compile(sample, "surfaces.md", "exec"), scope)
        scope["register_ui"](pool)
        manager = chat.session_manager
        session = manager.create_new_session()
        manager.set_current_session(session)
        manager.get_current_session().messages.extend(_make_messages(2, False))
        chat._display_current_session()
        qtbot.waitUntil(
            lambda: counts()["rings"] == 0 and counts()["bubble.user"] == counts()["bubble.assistant"] == 2,
            timeout=8000,
        )
        editor = ui("resolve", target="composer.editor")[0]["widget"]
        editor.insertPlainText("保留正在输入的草稿")
        send = ui("resolve", target="composer.send")[0]["widget"]
        send.set_stop_mode()
        assert ui("snapshot", target="composer")[0]["busy"]
        send.set_send_mode()
        qtbot.wait(400)
        assert window.grab().save(str(tmp_path / "glass.png"))
        assert all(r["paints"] for r in ui("stats") if r["target"].startswith("bubble."))
        for key in list(counts()):
            if key != "rings":
                ui("unregister", entry_id=key)
        assert editor.toPlainText() == "保留正在输入的草稿"
        editor.clear()
        _reset_to_empty_session(chat)
        qtbot.waitUntil(lambda: counts()["rings"] == 1, timeout=5000)
    finally:
        caps.release_plugin(name)
