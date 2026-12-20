"""同一进程、相同字体和插件，先渲染 dev 卡片，再渲染全局页面，比较完整 RGBA。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFontDatabase, QImage, qRgba

pytestmark = pytest.mark.ui


def _run_js(view, source, qtbot):
    result = {}
    view.runJavaScript(source, lambda value: result.setdefault("value", value))
    qtbot.waitUntil(lambda: "value" in result, timeout=8000)
    return result["value"]


def _compare(path, name, old, new):
    old.save(str(path / f"{name}-dev.png"))
    new.save(str(path / f"{name}-single.png"))
    width = max(old.width(), new.width())
    height = max(old.height(), new.height())
    diff = QImage(width, height, QImage.Format_ARGB32)
    diff.fill(0)
    count = 0
    if old != new:
        for y in range(height):
            for x in range(width):
                if not old.valid(x, y) or not new.valid(x, y) or old.pixel(x, y) != new.pixel(x, y):
                    diff.setPixel(x, y, qRgba(255, 0, 0, 255))
                    count += 1
    diff.save(str(path / f"{name}-difference.png"))
    print(
        f"PIXEL {name} dev={old.width()}x{old.height()} single={new.width()}x{new.height()} diff={count}/{width * height}"
    )
    return count


def _panels(card, mw):
    card.append_text("相同正文用于像素对照。\n\n第二段文本。")
    card.append_tool_result("read", {"path": "src/example.py"}, "示例工具结果", True, "parity-tool")
    card.update_todo_list(
        [{"content": "完成单测", "status": "completed"}, {"content": "核对结果", "status": "pending"}]
    )
    card.push_inline_items("artifacts", [{"path": "out/report.txt", "name": "测试报告"}])
    changes = card.ensure_inline_panel("file-changes")
    changes.set_changes(
        [{"path": f"src/example_{i}.py", "additions": i + 1, "deletions": i, "operations": []} for i in range(4)],
        mw,
        mw._displayed_session_id,
    )
    agents = card.ensure_inline_panel("subagent_run")
    agents.add_task("parity-agent", "测试代理", "核对重构显示", "test-model", 4)
    agents.set_task_tool_count("parity-agent", 2)


def _exercise(card, view, mw, qtbot, scenario, *, native):
    from app.widgets.transcript.adapter import TranscriptCardWidget

    if scenario == "panels":
        _panels(card, mw)
    elif scenario == "user":
        card.set_content("测试把一个文件放到成果栏")
        card.sync_width()
    elif scenario == "thought":
        card.append_reasoning("这里需要先阅读当前文件内容，再检查边界条件。")
        card.append_text("可以继续。")
    elif scenario == "text":
        card.append_text("相同正文用于像素对照。\n\n第二段文本。")
    else:
        card.append_reasoning("先检查输入，再核对结果。")
        card.append_tool_result("bash", {"command": "echo hello"}, "hello", True, "compare-bash")
        card.append_text("已放入成果栏：`演示数据.xlsx`。\n\n无需追问。", output_phase="final")
    if native:
        assert isinstance(card, TranscriptCardWidget)
        if card.role == "assistant":
            card.finish_streaming(history=True)
        view.set_cards([card.card], session_id=mw._displayed_session_id)
        qtbot.waitUntil(lambda: card._shell is not None and card._shell.isVisible(), timeout=8000)
        shell = card._shell
        web = view
    else:
        if card.role == "assistant":
            card.ensure_rendered()
            qtbot.waitUntil(lambda: card.viewer is not None and card.viewer._is_js_ready, timeout=20000)
        shell = card
        web = card.viewer
    if callable(getattr(web, "runJavaScript", None)):
        _run_js(
            web,
            "var s=document.createElement('style');s.textContent='*,*::before,*::after{transition:none!important;animation:none!important}';document.head.appendChild(s);1",
            qtbot,
        )
    qtbot.wait(550)

    def snap(name):
        qtbot.wait(620)
        if scenario == "panels":
            print(
                "THEME",
                native,
                _run_js(web, "JSON.stringify(['--text','--text-secondary','--text-muted','--border','--panel-soft'].map(k=>[k,getComputedStyle(document.documentElement).getPropertyValue(k)]))", qtbot),
            )
        if not native and scenario in ("focus", "thought"):
            _run_js(web, "reportHeight(true);1", qtbot)
            qtbot.wait(180)
        if scenario == "panels":
            # 固定转圈相位与时钟，不能把不同时间的帧当成同一帧。
            agents = shell.get_inline_panel("subagent_run")
            agents._stop_ticks()
            row = agents._rows["parity-agent"]
            row.set_rotation_angle(0)
            row.time_label.setText("⏱00:04")
            if row._elapsed_label_detail is not None:
                row._elapsed_label_detail.setText("00:04")
            qtbot.wait(30)
        if native:
            assert shell.viewer is None or card.role == "user"
            assert view.rect().contains(shell.geometry()), (view.rect(), shell.geometry())
            image = view.grab(shell.geometry()).toImage()
        else:
            image = shell.grab().toImage()
        if scenario != "user" and image.width() > 4:
            # The single page owns a 4px overlay scrollbar inside its WebView. The
            # legacy card snapshot excludes the chat area's scrollbar by design.
            image = image.copy(0, 0, image.width() - 4, image.height())
        return name, image.convertToFormat(QImage.Format_ARGB32)

    yield snap(scenario)
    if scenario == "panels":
        todo = shell._todo_panel
        artifacts = shell.get_inline_panel("artifacts")
        changes = shell.get_inline_panel("file-changes")
        agents = shell.get_inline_panel("subagent_run")
        for header in (todo._header, artifacts._header, changes.more, agents._rows["parity-agent"]):
            qtbot.mouseClick(header, Qt.LeftButton)
        yield snap("panel-details")
        for header in (todo._header, artifacts._header, shell._inline_panels["file-changes"].header, agents._header):
            qtbot.mouseClick(header, Qt.LeftButton)
        yield snap("panels-collapsed")
        assert todo.is_collapsed() and artifacts._collapsed and agents.is_collapsed()
        assert not changes.isVisible() and shell._inline_panels["file-changes"].collapsed
    elif scenario == "thought":
        for name in ("thought-open", "thought-closed"):
            assert _run_js(web, "document.querySelector('.think-block__summary').click();true", qtbot)
            yield snap(name)
    elif scenario == "focus":
        for name, selector in (
            ("process-open", ".dfx-group-button"),
            ("tool-open", ".tool-block .cm-collapsible__summary"),
            ("tool-closed", ".tool-block .cm-collapsible__summary"),
            ("process-closed", ".dfx-group-button"),
        ):
            assert _run_js(
                web,
                f"(function(){{var b=document.querySelector('{selector}');if(!b||!b.offsetHeight)return false;b.click();return true}})()",
                qtbot,
            )
            yield snap(name)


@pytest.mark.parametrize("scenario", ["panels", "text", "focus", "user", "thought"])
def test_transcript_pixel_parity(ui_app, qtbot, tmp_path, monkeypatch, scenario):
    from app.plugins.contracts import message_layout
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
    from app.utils.config import Settings
    from app.widgets.message_card import _LegacyMessageCard
    from app.widgets.transcript.adapter import TranscriptCardWidget

    tm, mw = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    for plugin_name, panel_id in (
        ("artifacts-manager", "artifacts"),
        ("system-file-changes", "file-changes"),
        ("system-subagent", "subagent_run"),
    ):
        if registry.get_card_inline_panel(panel_id) is None:
            registry.ensure_plugin_loaded(plugin_name, plugins / plugin_name)
    if not registry.get_ui_module("message_output:focus-summary"):
        registry.ensure_plugin_loaded("system-message-output", plugins / "system-message-output")
    mode = registry.get_ui_module("message_output:focus-summary") if scenario == "focus" else message_layout.ORIGINAL
    assert mode
    monkeypatch.setattr(message_layout, "selected_mode", lambda: mode)
    monkeypatch.setattr(Settings.get_instance().ui_message_identity, "value", scenario in ("text", "user"))
    for font in ("msyh.ttc", "msyhbd.ttc", "arial.ttf"):
        path = Path("C:/Windows/Fonts") / font
        if path.exists():
            QFontDatabase.addApplicationFont(str(path))
    tm.resize(1280, 1140)
    tm.set_workbench_visible(False, animate=False)
    qtbot.wait(250)
    view = mw._transcript_view
    view.refresh_all_cards()
    sid = mw._displayed_session_id
    view.set_cards([], session_id=sid)
    args = dict(
        role="user" if scenario == "user" else "assistant",
        chat_host=mw,
        animate_entry=False,
        timestamp="12-20 22:56",
        model_name="test-model",
    )
    mw.chat_layout.removeWidget(view)
    view.hide()
    view.setParent(None)
    old = _LegacyMessageCard(parent=mw.chat_container, **args)
    mw.chat_layout.setContentsMargins(6, 8, 6, 2)
    mw.chat_layout.setAlignment(Qt.AlignBottom)
    align = Qt.AlignBottom | Qt.AlignRight if scenario == "user" else Qt.AlignBottom
    mw.chat_layout.insertWidget(0, old, 0, align)
    old.show()
    try:
        expected = dict(_exercise(old, view, mw, qtbot, scenario, native=False))
    finally:
        mw.chat_layout.removeWidget(old)
        old.hide()
        old.deleteLater()
        mw.chat_layout.setContentsMargins(0, 0, 0, 0)
        mw.chat_layout.setAlignment(Qt.Alignment())
        view.attach_to(mw)
    qtbot.wait(150)
    new = TranscriptCardWidget(**args)
    try:
        actual = dict(_exercise(new, view, mw, qtbot, scenario, native=True))
        print("PIXEL DIR", tmp_path)
        diff = {name: _compare(tmp_path, name, image, actual[name]) for name, image in expected.items()}
        assert not any(diff.values()), diff
    finally:
        new.cleanup()
