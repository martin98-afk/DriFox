"""真实消息视图里的子代理回信布局与两个独立的按钮。"""

import json
from pathlib import Path
import runpy

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_subagent_mail_layout_and_independent_actions(qtbot, request):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    plugin = Path(__file__).resolve().parents[2] / "plugins/system-subagent/ui/mail_quote.py"
    render = runpy.run_path(str(plugin))["render_subagent_mail_quote"]
    mail = {
        "label": "回信一致性检查 SubagentWithLongUnbrokenName",
        "event_id": "mail-1",
        "turn_id": "turn-1",
        "kind": "question",
        "body": "任务 " + "1" * 36 + " 需要检查 `" + "long_path_" * 5 + "/conversation_engine/subagent_quote.py`。",
    }
    second = dict(mail, kind="final", event_id="mail-2", body="完成\n一\n二\n三\n四")
    view = CodeWebViewer()
    qtbot.addWidget(view)
    request.addfinalizer(view.cleanup)
    view.resize(740, 650)
    view.show()
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
    js = view._run_js_sync
    actions = []
    view.contextActionRequested.connect(lambda *args: actions.append(args))

    def show(answered=False):
        html = render(dict(mail, answered=answered)) + render(second)
        js(f"""
            document.documentElement.style.setProperty('--dfx-font-size', '18px');
            document.getElementById('content-placeholder').innerHTML = {json.dumps(html)};
            restoreCollapsibleStates();
        """)

    show()
    for width in (740, 282, 263):
        view.setFixedWidth(width)
        qtbot.waitUntil(lambda: abs(js("window.innerWidth") - width) < 10)
        if width == 263:
            js("""
                document.documentElement.style.setProperty('--dfx-font-size', '19px');
                document.getElementById('content-placeholder').style.width = '217px';  // 加上与运行栏对齐的左右各 4px
            """)
            assert js("document.querySelector('.smp-body').clientWidth") == 225
        assert js("""Array.from(document.querySelectorAll('.smp-quote')).every(block => {
            const rect = key => block.querySelector(key).getBoundingClientRect();
            const link = rect('.context-tag'), toggle = rect('.cm-collapsible__summary');
            const body = block.querySelector('.smp-body');
            const textStart = body.getBoundingClientRect().left + parseFloat(getComputedStyle(body).paddingLeft);
            return Math.abs(rect('.smp-avatar').top - rect('.smp-id').top) < 2
                && link.width >= 20 && link.left >= toggle.right && link.right <= block.getBoundingClientRect().right + 1
                && rect('.smp-who').right <= toggle.right + 1 && rect('.smp-state').right <= toggle.right + 1
                && body.scrollWidth <= body.clientWidth + 1 && block.scrollWidth <= block.clientWidth + 1
                && Math.abs(textStart - rect('.smp-who').left) <= 1;
        })""")

    # 与子代理栏同一套固定图标和字号。切换字号时直接更新现有卡片。
    for font in (14, 18, 21, 24):
        js(f"document.documentElement.style.setProperty('--dfx-font-size', '{font}px')")
        sizes = js("""(() => {
            const size = s => parseFloat(getComputedStyle(document.querySelector(s)).fontSize);
            const box = s => {
                const b = document.querySelector(s).getBoundingClientRect();
                return [b.width, b.height];
            };
            return [box('.smp-avatar'), box('.smp-icon'), size('.smp-who'), size('.smp-body'),
                    size('.smp-tag'), size('.smp-foot .context-tag')];
        })()""")
        assert sizes[:4] == [[24, 24], [16, 16], font - 2, font - 2]
        detail = 11 + round((font - 14) * 0.6)
        assert [round(n) for n in sizes[4:]] == [detail, detail]

    def expanded():
        return js("""Array.from(document.querySelectorAll('.smp-head button[aria-expanded]'),
                        b => b.getAttribute('aria-expanded'))""")

    assert js("document.querySelector('.smp-who').textContent") == mail["label"]
    assert js("document.querySelector('.smp-body').textContent") == mail["body"].replace("`", "")
    assert expanded() == ["true", "false"]
    js("document.querySelector('.smp-who').click()")
    qtbot.waitUntil(lambda: expanded() == ["false", "false"])
    qtbot.waitUntil(lambda: js("document.querySelector('.cm-collapsible__body').offsetHeight") == 0)
    show(answered=True)
    assert js("document.querySelector('.smp-tag').textContent") == "已回复"
    js("document.querySelector('.smp-foot button').click()")
    qtbot.waitUntil(lambda: bool(actions))
    assert actions == [("turn-1", "subagent-open-session")]
    assert expanded() == ["false", "false"]
    js("document.querySelectorAll('.smp-caret')[1].click()")
    qtbot.waitUntil(lambda: expanded() == ["false", "true"])
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.cm-collapsible__body')[1].offsetHeight") > 0)
