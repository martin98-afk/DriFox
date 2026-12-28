# -*- coding: utf-8 -*-
"""欢迎卡片「助手」tab（welcome_panel）渲染回归。

覆盖三条线上口径：
1. 当前助手与对话按钮先于预览区；
2. 记忆/经验开关只管注入，关闭后预览照常；
3. 记忆只渲染当前范围，切换后正确回显。
"""

import importlib.util
import sys
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "assistant_hub"


@pytest.fixture(scope="module")
def hub():
    """按插件运行时的方式加载 assistant_hub_manager（固定模块名）。"""
    spec = importlib.util.spec_from_file_location("assistant_hub_manager", PLUGIN_DIR / "assistant_manager.py")
    mod = importlib.util.module_from_spec(spec)
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "assistant_hub_manager", mod)
        spec.loader.exec_module(mod)
        yield mod


@pytest.fixture()
def panel(hub, tmp_path):
    hub.AssistantManager.reset_instance()
    mgr = hub.AssistantManager.get_instance(root_dir=str(tmp_path / "hub"))
    a = mgr.create("测试助手")
    workdir = tmp_path / "proj"
    workdir.mkdir()
    mgr.append_memory_entry(a.id, "工程方法论", "第一条记忆内容")
    mgr.write_project_memory(a.id, str(workdir), "# 项目动态沉淀\n## 测试与工具链\n- 项目条目内容\n")
    mgr.append_daily(a.id, str(workdir), "日志正文", date="2026-12-04", summary="日志摘要内容")
    mgr.experience_record(a.id, "诊断方法论", "一条经验内容")

    sys.path.insert(0, str(PLUGIN_DIR / "ui"))
    import welcome_panel

    importlib.reload(welcome_panel)
    ctx = {"window_id": "w-test", "project_root": str(workdir), "project_name": "proj"}
    welcome_panel.remember_selection("w-test", a.id)
    yield welcome_panel, mgr, a, ctx
    hub.AssistantManager.reset_instance()


def test_layout_and_actions(panel):
    mod, mgr, a, ctx = panel
    mgr.create("备用助手")
    html = mod.render_welcome_panel(ctx)
    preview = html.index('class="ah2-grid"')
    assert html.count('class="ah2-pn"') == 2
    assert html.index(f'data-type="{mod.ACTION_SELECT}" data-content="{a.id}"') < preview
    assert html.index(f'data-type="{mod.ACTION_INSERT}" data-content="测试助手"') < preview
    assert f'data-content="{a.id}|memory"' in html
    assert f'data-content="{a.id}|experience"' in html
    assert "用此助手对话" in html


def test_memory_preview_three_scopes(panel):
    mod, mgr, a, ctx = panel
    previews = {"global": "第一条记忆内容", "project": "项目条目内容", "daily": "日志摘要内容"}
    for scope, text in previews.items():
        mod.remember_tab(ctx["window_id"], scope)
        html = mod.render_welcome_panel(ctx)
        assert f'aria-pressed="true" data-type="{mod.ACTION_TAB}" data-content="{scope}"' in html
        assert text in html
        assert all(other not in html for other in previews.values() if other != text)
        assert "一条经验内容" in html

    mod.remember_selection("other", a.id)
    assert "第一条记忆内容" in mod.render_welcome_panel({**ctx, "window_id": "other"})


def test_switch_only_affects_injection(panel):
    mod, mgr, a, ctx = panel
    mgr.reload_from_disk()
    a = mgr.get(a.id)
    a.memory_enabled = False
    a.experience_enabled = False
    mgr.update(a)

    html = mod.render_welcome_panel(ctx)
    # 关闭后条目照常可见
    assert "第一条记忆内容" in html
    assert "一条经验内容" in html
    # 开关落到 off 态并带说明
    assert html.count("ah2-sw off") == 2
    assert html.count("已关闭 · 不注入对话") >= 2


def test_servo_welcome_layout_and_keyboard(panel, qtbot, monkeypatch):
    from types import SimpleNamespace

    from PyQt5.QtCore import Qt

    import plugins.qt_frontend.widgets.message_card as mc
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要 Servo 宿主")
    mod, mgr, _, ctx = panel
    other = mgr.create("备用助手")
    for i in range(10):
        mgr.create(f"助手 {i}")

    viewer = CodeWebViewer(light=True)
    qtbot.addWidget(viewer)
    viewer.resize(820, 470)
    viewer.show()
    qtbot.waitUntil(lambda: viewer._is_js_ready, timeout=10000)
    card = SimpleNamespace(viewer=viewer, _lazy_rendered=True, _get_welcome_window_context=lambda: ctx)
    monkeypatch.setattr(mc, "_render_plugin_tab_html", lambda mode, ctx: mod.render_welcome_panel(ctx))

    def evaluate(script):
        result = []
        viewer.page().runJavaScript(script, result.append)
        qtbot.waitUntil(lambda: bool(result), timeout=5000)
        return result[0]

    def refresh():
        assert mc.MessageCard._refresh_welcome_plugin_incremental(card, "assistants")

    evaluate("document.getElementById('content-placeholder').innerHTML='<div id=welcome-plugin-root></div>'")
    refresh()
    selector = "document.getElementById('ah2-picker')"
    dimensions = """(() => {
        const box = s => document.querySelector(s).getBoundingClientRect();
        const panes = [...document.querySelectorAll('.ah2-pn')].map(e => e.getBoundingClientRect().top);
        return {height: box('.ah2').height, sameRow: panes[0] === panes[1],
                experienceGap: box('.ah2-pn:last-child .ah2-pf').top -
                               box('.ah2-pn:last-child .ah2-lst').bottom,
                chatBottom: box('.ah2-go').bottom, previewTop: box('.ah2-grid').top,
                pageHeight: innerHeight, horizontalOverflow: document.body.scrollWidth > innerWidth};
    })()"""
    wide = evaluate(dimensions)
    assert wide["sameRow"]
    assert 0 < wide["experienceGap"] <= 12
    viewer.resize(340, 365)
    qtbot.waitUntil(lambda: evaluate("innerWidth") <= 340)
    narrow = evaluate(dimensions)
    assert not narrow["sameRow"]
    assert not narrow["horizontalOverflow"]
    assert narrow["chatBottom"] < min(narrow["previewTop"], narrow["pageHeight"])

    actions = []
    viewer.contextActionRequested.connect(lambda content, kind: actions.append((kind, content)))
    viewer.setFocus()
    evaluate(f"{selector}.focus()")
    qtbot.keyClick(viewer, Qt.Key_Return)
    qtbot.waitUntil(lambda: evaluate(f"{selector}.parentElement.open"))
    assert evaluate(dimensions)["height"] == narrow["height"]
    assert not evaluate(dimensions)["horizontalOverflow"]
    evaluate(f"document.querySelector('[data-content=\"{other.id}\"]').focus()")
    qtbot.keyClick(viewer, Qt.Key_Return)
    qtbot.waitUntil(lambda: len(actions) == 1)
    assert actions == [(mod.ACTION_SELECT, other.id)]
    mod.remember_selection(ctx["window_id"], other.id)
    refresh()
    assert evaluate("document.activeElement.id") == "ah2-picker"
    assert not evaluate(f"{selector}.parentElement.open")
    assert evaluate("document.querySelector('.ah2-go').dataset.content") == "备用助手"

    evaluate("document.getElementById('ah2-mp').focus()")
    qtbot.keyClick(viewer, Qt.Key_Space)
    qtbot.waitUntil(lambda: len(actions) == 2)
    assert actions[-1] == (mod.ACTION_TAB, "project")
    mod.remember_tab(ctx["window_id"], "project")
    refresh()
    assert evaluate("document.activeElement.id") == "ah2-mp"
    assert evaluate("document.getElementById('ah2-mp').getAttribute('aria-pressed')") == "true"
