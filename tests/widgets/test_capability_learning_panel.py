"""能力学习列表在真实 Servo 设置桥上的交互。"""

import json
from importlib import import_module

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path

page = import_module("plugins.capability-manager.ui.page")


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_learning_summary_expands_and_keeps_context(qtbot, monkeypatch):
    changes = []

    def records(raw):
        req = json.loads(raw)
        if req.get("mode"):
            changes.append((req["lesson"], req["mode"]))
        items = []
        for i, tools in enumerate((["write", "edit"], ["grep", "read", "edit"], ["read", "edit", "read"])):
            items.append(
                dict(
                    id=str(i),
                    title="组合工具完成任务",
                    method=True,
                    scope="example",
                    tools=tools,
                    mode=dict(changes).get(str(i), "auto"),
                    stage="待修正",
                    advice="上次调用失败，核对输入或换用其他候选。",
                    effect="暂无完整验证，自动模式不会推荐这条路径。",
                    evolution=["未通过"],
                    verified=0,
                    attempts=1,
                    recovered=0,
                    reused=0,
                    failures=1,
                    date=["12-26 11:49", "12-26 11:32", "12-25 16:10"][i],
                )
            )
        if req["stage"] == "已验证":
            items = []
        elif not req["stage"]:
            items.append({**items[0], "id": "pending", "stage": "待验证", "advice": "回读确认结果。"})
        return dict(rows=items, counts={"已验证": 0, "待验证": 1, "待修正": 3}, total=len(items), page=1, more=False)

    monkeypatch.setattr("plugins.tool_runtime.runtime.capability_experience.records", records)
    monkeypatch.setattr(
        page.CapabilityPage,
        "snapshot",
        lambda self: {"sections": [{"rows": [{"type": "capabilities", "tab": "learning"}]}], "values": {}},
    )
    widget = page.CapabilityPage()
    qtbot.addWidget(widget)
    widget.resize(464, 797)
    widget.show()

    def run(script):
        out = []
        widget._view.runJavaScript(script, out.append)
        qtbot.waitUntil(lambda: bool(out), timeout=5000)
        return out[0]

    def click(selector):
        assert run(
            f"""(()=>{{const n=document.querySelector('{selector}');if(!n)return false;n.click();return true}})()"""
        )

    qtbot.waitUntil(lambda: not widget._loading, timeout=15000)
    qtbot.waitUntil(lambda: run("document.querySelectorAll('.ca-result').length") == 4, timeout=10000)
    assert run("document.querySelector('.ca-result-head').textContent.startsWith('write → edit')")
    assert run("document.querySelector('.ca-proof').hidden")
    assert run("document.querySelectorAll('.ca-lesson-rule').length") == 4
    click(".ca-history-period .select")
    click('.menu [data-value="待修正"]')
    qtbot.waitUntil(lambda: run("document.querySelector('.ca-history-period .select').textContent") == "待修正 3")
    assert run("document.querySelectorAll('.ca-common-advice').length") == 1
    assert run("document.querySelectorAll('.ca-lesson-rule').length") == 0
    click(".ca-disclose")
    assert run("document.querySelector('.ca-disclose').getAttribute('aria-expanded')") == "true"
    assert run("document.querySelector('.ca-proof').textContent.includes('方法验证 0/1')")
    assert run(
        "[...document.querySelectorAll('.ca-main,.ca-result,.ca-proof')].every(e=>e.scrollWidth<=e.clientWidth+1)"
    )
    click(".ca-result .ca-segment:nth-child(3)")
    qtbot.waitUntil(lambda: changes == [("0", "pause")])
    qtbot.waitUntil(lambda: run("document.querySelector('.ca-result-foot').textContent.includes('暂停复用')"))
    assert run("!document.querySelector('.ca-proof').hidden")
    click(".ca-disclose")
    click(".ca-history-period .select")
    click('.menu [data-value="已验证"]')
    qtbot.waitUntil(lambda: run("!!document.querySelector('.ca-history-empty')"))
    assert run("document.querySelector('.ca-history-period .select').textContent") == "已验证 0"
