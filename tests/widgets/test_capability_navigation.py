"""真实 Servo 中校验能力页多词检索、切换、窄屏返回和主题切换。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.utils import theme_mode
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.servo_view import servo_host_path

page = import_module("plugins.capability-manager.ui.page")


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_management_requires_explicit_confirmation(qtbot, monkeypatch):
    from types import SimpleNamespace
    from PyQt5.QtWidgets import QApplication, QLabel, QPushButton, QScrollArea, QWidget

    calls = []

    def change(cfg, enabled):
        cfg.ai_capability_management.value = enabled
        calls.append(enabled)

    cfg = SimpleNamespace(ai_capability_management=SimpleNamespace(value=False))
    monkeypatch.setattr(page.CapabilityPage, "payload", lambda self, tab: {
        "tools": {"loading": {"managed": cfg.ai_capability_management.value, "managerAvailable": True}}
    })
    monkeypatch.setattr(page.CapabilityPage, "snapshot", lambda self: {
        "sections": [{"rows": [{"type": "capabilities", "tab": "overview"}]}], "values": {}
    })
    monkeypatch.setattr(page, "capability_management", SimpleNamespace(set_management_enabled=change))
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(920, 680)
    panel = page.CapabilityPage(parent=host)
    panel.cfg = cfg
    panel.setGeometry(12, 16, 392, 640)
    host.show()
    key = "ai_capability_management"

    def click(text):
        dialog = panel._management_dialog
        next(b for b in dialog.findChildren(QPushButton) if b.text() == text).click()
        qtbot.waitUntil(lambda: panel._management_dialog is None)

    def switch(action=""):
        out = []
        panel._view.runJavaScript(
            """(()=>{const b=document.querySelector('[data-key="ai_capability_management"]');
            if(!b)return '';""" + action + "return b.getAttribute('aria-checked')})()", out.append
        )
        qtbot.waitUntil(lambda: bool(out), timeout=5000)
        return out[0]

    qtbot.waitUntil(lambda: not panel._loading, timeout=15000)
    qtbot.waitUntil(lambda: switch() == "false")
    assert switch("b.click();") == "false"
    qtbot.waitUntil(lambda: panel._management_dialog is not None)
    first = panel._management_dialog
    assert first.parentWidget() is panel and first.geometry() == panel.rect()
    assert not first.isWindow() and not first.isModal() and QApplication.activeModalWidget() is None
    assert first.rect().contains(first.widget.geometry())
    assert host.childAt(700, 300) is None
    panel.resize(340, 570)
    qtbot.waitUntil(lambda: first.geometry() == panel.rect())
    assert first.rect().contains(first.widget.geometry())
    assert host.childAt(700, 300) is None
    panel.resize(340, 320)
    scroll = first.findChild(QScrollArea)
    qtbot.waitUntil(lambda: scroll.verticalScrollBar().maximum() > 0)
    assert first.rect().contains(first.widget.geometry())
    assert all(first.rect().contains(b.mapTo(first, b.rect().bottomRight())) for b in first.findChildren(QPushButton))
    panel.resize(392, 640)
    qtbot.waitUntil(lambda: scroll.verticalScrollBar().maximum() == 0)
    text = "".join(label.text() for label in first.findChildren(QLabel))
    for term in ("常用技能", "工具", "钩子", "插件模型", "子代理", "MCP", "密钥", "保留"):
        assert term in text
    panel.write_value(key, "true")
    assert panel._management_dialog is first and not calls
    click("取消")
    assert not calls
    panel.write_value(key, "true")
    panel._management_dialog.reject()
    qtbot.waitUntil(lambda: panel._management_dialog is None)
    assert not calls
    panel.write_value(key, "true")
    click("允许并开启")
    panel.write_value(key, "true")
    assert calls == [True] and panel._management_dialog is None
    qtbot.waitUntil(lambda: switch() == "true")
    switch("b.click();")
    qtbot.waitUntil(lambda: calls == [True, False])
    assert calls == [True, False] and panel._management_dialog is None
    panel.write_value(key, "true")
    panel.hide()
    qtbot.waitUntil(lambda: panel._management_dialog is None)
    assert calls == [True, False]


def test_overview_omits_token_estimation(monkeypatch):
    from types import SimpleNamespace

    class Inventory(page.CapabilityActions):
        cfg = SimpleNamespace(llm_enabled_skills=SimpleNamespace(value=["a"]))
        _skills_cache = [dict(name="a", is_system=True, description="示例")]

    inventory = Inventory()
    calls = []
    monkeypatch.setattr(inventory, "_skills_summary_text", lambda *args: calls.append(args) or "摘要")
    summary = page.CapabilityPage._data(inventory, "skills", overview=True)
    assert not calls and summary["groups"][0]["items"][0]["checked"]
    detail = page.CapabilityPage._data(inventory, "skills")
    assert calls == [(1, 1)] and detail["groups"] == summary["groups"]


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_retry_keeps_search_and_recovers_list(qtbot, monkeypatch):
    item = dict(key="agent:plan", id="plan", label="制定计划", checked=True, detail="规划")
    replies = iter([{"error": "读取失败"}, {"groups": [dict(label="开发", items=[item])]}])

    def payload(self, tab):
        if tab == "overview":
            return {"agents": {"error": "读取失败"}}
        assert tab == "agents"
        return next(replies)

    monkeypatch.setattr(page.CapabilityPage, "payload", payload)
    monkeypatch.setattr(
        page.CapabilityPage,
        "snapshot",
        lambda self: {"sections": [{"rows": [{"type": "capabilities", "tab": "overview"}]}], "values": {}},
    )
    panel = page.CapabilityPage()
    qtbot.addWidget(panel)
    panel.resize(800, 450)
    panel.show()

    def run(script):
        out = []
        panel._view.runJavaScript("(()=>{" + script + "})()", out.append)
        qtbot.waitUntil(lambda: bool(out), timeout=5000)
        return out[0]

    qtbot.waitUntil(lambda: not panel._loading, timeout=15000)
    qtbot.waitUntil(lambda: run("return !!document.querySelector('.ca-tile')"))
    assert run("""
        const tile=Array.from(document.querySelectorAll('.ca-tile')).find(t=>t.textContent.includes('点击重试'));
        if(!tile)return false;
        tile.click();
        return tile.textContent.includes('智能体');
    """)
    qtbot.waitUntil(lambda: run("return !!document.querySelector('.ca-empty-text button')"))
    assert run("""
        const q=document.querySelector('.ca-query');
        q.value='plan';q.oninput();
        const retry=document.querySelector('.ca-empty-text button');
        retry.click();
        return retry.textContent==='重新加载';
    """)
    qtbot.waitUntil(lambda: run("return document.querySelector('.ca-name')?.offsetHeight>0"))
    assert run("""
        return document.querySelector('.ca-query').value==='plan' &&
            document.querySelector('.ca-name').textContent.includes('制定计划');
    """)


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_filter_and_keyboard_return(qtbot, monkeypatch):
    items = [
        dict(key=f"agent:{i}", label=name, checked=i % 3 != 1, detail=detail)
        for i, (name, detail) in enumerate(
            (
                ("代码审查", "检查变更，标出需要关注的风险并给出修改建议。"),
                ("文档助手", "整理项目资料，撰写使用说明。"),
                ("测试助手", "覆盖边界条件，检查回归。"),
                ("界面设计", "检查交互细节和页面布局。"),
            )
        )
    ]
    monkeypatch.setattr(page.CapabilityPage, "payload", lambda self, tab: {"groups": [dict(label="开发", items=items)]})
    monkeypatch.setattr(
        page.CapabilityPage,
        "snapshot",
        lambda self: {"sections": [{"rows": [{"type": "capabilities", "tab": "agents"}]}], "values": {}},
    )
    panel = page.CapabilityPage()
    qtbot.addWidget(panel)
    panel.resize(800, 450)
    panel.show()

    def run(script):
        out = []
        panel._view.runJavaScript("(()=>{" + script + "})()", out.append)
        qtbot.waitUntil(lambda: bool(out), timeout=5000)
        return out[0]

    qtbot.waitUntil(lambda: not panel._loading, timeout=15000)
    qtbot.waitUntil(lambda: run("return document.querySelectorAll('.ca-name').length") == 4, timeout=10000)
    assert run("""
        window.original=document.querySelector('.ca-name');
        const q=document.querySelector('.ca-query');
        q.value='开发 测试';q.oninput({isComposing:true});
        return document.querySelector('.ca-dtitle').textContent==='代码审查';
    """)
    assert run("""
        const q=document.querySelector('.ca-query');
        q.oninput();
        return document.querySelector('.ca-dtitle').textContent==='测试助手' && original.isConnected;
    """)
    assert run("""
        const q=document.querySelector('.ca-query');
        q.value='无结果';q.oninput();
        return document.querySelector('.ca-empty-text').offsetHeight>0 && !document.querySelector('.ca-name.selected');
    """)
    assert run("""
        document.querySelector('.ca-clear').click();
        return original===document.querySelector('.ca-name') && original.offsetHeight>0 &&
            document.querySelector('.ca-clear').hidden && document.activeElement===document.querySelector('.ca-query');
    """)
    # 关闭的助手仍可按名字查到；解除筛选不应同时清空搜索词或误启用助手。
    assert run("""
        document.querySelectorAll('.ca-choices button')[1].click();
        const q=document.querySelector('.ca-query');
        q.value='开发 文档';q.oninput();
        return !!document.querySelector('.ca-empty-text button');
    """)
    assert run("""
        const empty=document.querySelector('.ca-empty-text');
        const text=empty.textContent;
        empty.querySelector('button').click();
        return text.includes('1 个匹配项') && document.querySelector('.ca-query').value==='开发 文档' &&
               document.querySelectorAll('.ca-name').length===1 &&
               document.querySelector('.ca-dtitle').textContent==='文档助手';
    """)
    assert not items[1]["checked"]
    assert run("""
        const q=document.querySelector('.ca-query');
        q.value='不存在';q.oninput();
        document.querySelector('.ca-empty-text button').click();
        return q.value==='' && document.querySelectorAll('.ca-name').length===4;
    """)
    old_mode = theme_mode.current_mode()
    try:
        for mode, width in (("dark", 800), ("light", 420)):
            theme_mode.set_mode(mode, save=False)
            monkeypatch.setattr(Animations, "motion_enabled", lambda mode=mode: mode == "dark")
            panel.resize(width, 450)
            panel.refresh_style()
            qtbot.waitUntil(lambda: run(f"return Math.abs(innerWidth-{width})<5"))
            qtbot.waitUntil(
                lambda: (
                    run("return getComputedStyle(document.documentElement).getPropertyValue('--hover-ms').trim()")
                    == (f"{Animations.HOVER_MS}ms" if mode == "dark" else "0ms")
                )
            )
            assert run("return document.querySelector('.caps').scrollWidth<=innerWidth+1")
            assert run("return document.querySelectorAll('.ca-name.selected').length<=1")
        assert run("""
            const q=document.querySelector('.ca-query');
            q.value='设计';q.oninput();
            q.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));
            return document.querySelector('.ca-dtitle').textContent==='界面设计';
        """)
        assert run("""
            document.querySelector('.ca-back').click();
            const row=document.querySelector('.ca-name.selected');
            return row.offsetHeight>0 && row.getAttribute('aria-expanded')==='false' &&
                   row.textContent.includes('设计') && document.querySelectorAll('.ca-name.selected').length===1;
        """)
    finally:
        theme_mode.set_mode(old_mode, save=False)
