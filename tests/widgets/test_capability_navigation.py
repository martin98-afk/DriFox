"""真实 Servo 中校验能力页多词检索、切换、窄屏返回和主题切换。"""

from importlib import import_module

import pytest

from plugins.qt_frontend.utils import theme_mode
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.servo_view import servo_host_path

page = import_module("plugins.capability-manager.ui.page")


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
