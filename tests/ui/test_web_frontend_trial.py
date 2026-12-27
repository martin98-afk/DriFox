"""在临时 DriFox 实例中用内置 Servo 验证整窗网页。"""

import json
import runpy
import shutil
from pathlib import Path

import pytest

from tools.eol_guard import write_text_keep_eol as write

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.ui


def test_web_frontend_roundtrip_and_rollback(tmp_path, monkeypatch):
    from drifox_zero import sdk
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if not servo_host_path():
        pytest.skip("当前平台没有 Servo 宿主")
    monkeypatch.setattr(sdk, "get_app_data_dir", lambda: tmp_path)
    run = runpy.run_path(str(ROOT / "plugins/system-skills/tools/plugin_workspace.py"))["_workspace"]
    args = dict(name="web-test", ui="web-frontend")
    assert run("create", **args).success
    draft = tmp_path / "plugin-drafts/web-test"
    page = draft / "ui/index.html"
    manifest = draft / ".drifox-plugin/plugin.json"
    assert "ui/index.html" in run("check", **args).error
    config = json.loads(manifest.read_bytes())
    assert "session.active" not in config["capabilities"]
    config["capabilities"].append("session.active")
    write(manifest, json.dumps(config))
    shutil.copy2(ROOT / "tests/ui/fixtures/web_frontend.html", page)
    original = page.read_bytes()
    write(draft / "ui/designs.json", '{"left":{},"right":{}}')
    steps = [dict(action="click", target="star"), dict(action="contains", target="star", text="已经点亮")]
    match = run("compare", **args, steps=steps)
    assert match.success, match.error
    assert match.image_data["mime"] == "image/png"
    assert match.data["order"] == ["left", "right"]
    for row in match.data["rows"]:
        assert row["views"]["narrow"]["输入"][2] < 600
        assert {"keyboard", "same_session", "stop_stream", "new", "contains(star)", "exit"} <= set(row["steps"])
    result = run("choose", **args, round_id=match.data["round_id"], winner="left", reason="左侧按钮位置更靠近对话区")
    assert result.success, result.error
    write(page, "<html>broken</html>")
    broken = run("compare", **args)
    assert not broken.success
    assert page.read_bytes() == original
    assert not (tmp_path / "plugins").exists()


def test_web_tool_history_and_live_text(monkeypatch):
    from drifox_zero import sdk

    for symbol in ("WebView", "register_chat_frontend"):
        monkeypatch.setattr(sdk, symbol, object, raising=False)
    adapter = ROOT / "plugins/system-skills/skills/ui-plugin-creator/assets/web_frontend/__init__.py"
    project = runpy.run_path(str(adapter))["_project"]
    state = {
        "messages": [
            {"role": "user", "content": "第一问"},
            {
                "role": "assistant",
                "content": "先查文件。",
                "reasoning_content": "不显示",
                "tool_calls": [
                    {"id": "a", "function": {"name": "read", "arguments": '{"path":"file"}'}},
                    {"id": "b", "function": {"name": "list", "arguments": {}}},
                ],
            },
            {"role": "tool", "tool_call_id": "b", "content": "清单"},
            {"role": "tool", "tool_call_id": "a", "content": [{"type": "text", "text": "正文" * 300}]},
            {
                "role": "assistant",
                "content": [{"type": "tool_result", "tool_call_id": "b", "success": False, "result": "找不到"}],
            },
        ],
        "stream": {"text": "先查文件。新段落", "reasoning": "忽略"},
    }
    text, tools = project(state, True)
    assert [item["text"] for item in text] == ["第一问", "先查文件。", "新段落"]
    assert [t["name"] for t in tools] == ["read", "list"]
    assert tools[0]["arguments"] == '{"path":"file"}'
    assert tools[0]["result"] == "正文" * 250 + "…"
    assert tools[1]["result"] == "找不到" and tools[1]["status"] == "error"
    state["messages"].extend(
        [
            {"role": "user", "content": "第二问"},
            {"role": "assistant", "tool_calls": [{"id": "c", "function": {"name": "read"}}]},
        ]
    )
    text, tools = project(state, False)
    assert tools[-1]["turn"] == 1 and tools[-1]["status"] == "pending"
    assert text[-1] == {"role": "user", "text": "第二问"}


def test_web_markup_and_code_are_isolated():
    from plugins.qt_frontend.capabilities.web_markdown import markdown_html

    raw = """## 海底
**加粗** *斜体* ~~删除~~ `x=1`

> 引用

| 项目 | 状态 |
|---|---|
| A | B |

- [x] 记录
- [ ] 复测

```python
print("<body>")
```

[链接](https://example.org/page) [跳转](javascript:alert)
<script>confirm(1)</script><img src=x onerror=alert(1)>
"""
    result = markdown_html(raw)
    for tag in ("h2", "table", "ul", "del", "pre", "code", "strong", "em", "blockquote", "span"):
        assert f"<{tag}" in result
    assert "data-copy-code" in result and "&lt;body&gt;" in result
    assert '<a href="https://example.org/page"' in result
    assert "<script" not in result and "<img" not in result and 'href="javascript:' not in result
    assert "<table" not in markdown_html("普通文字")
    import re

    code = markdown_html("```html\n</script>\n```")
    assert "</script>" not in code and "&lt;/script&gt;" in re.sub("<[^>]+>", "", code)


def test_web_approval_rechecks_identity_and_keeps_background_tasks(qapp, monkeypatch):
    from types import SimpleNamespace
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.capabilities import web_chat

    calls = []
    window = QWidget()
    snap: dict = dict(session_id="s", request_id="r", pending=dict(type="permission_requested", call_id="c"))
    backend = SimpleNamespace(session_snapshot=lambda sid: snap)
    owner = SimpleNamespace(
        backend=backend,
        _manual_permission_id="c",
        _pending_permission_id="c",
        _on_permission_decided=lambda *args: calls.append(args),
        _question_tool_call_id="",
        question_control_answer=lambda *args: calls.append(args),
    )
    monkeypatch.setattr(web_chat, "_active_owner", lambda sid: owner)
    api = SimpleNamespace(current="s", _active=True, _closed=False)
    desk = web_chat.WebChat(window, api)
    desk.timer.stop()
    try:
        key = web_chat._identity("s", snap)
        desk.key = key
        snap["request_id"] = "later"
        monkeypatch.setattr(desk, "refresh", lambda: None)
        desk.respond(key, "allow", "")
        assert not calls
        snap["request_id"] = "r"
        owner._manual_permission_id = ""
        desk.respond(key, "allow", "")
        assert not calls
        owner._manual_permission_id = "c"
        desk.respond(key, "deny", "取消")
        desk.respond(key, "allow", "")
        assert calls == [("deny", "", "取消")]
        snap["pending"]["type"] = "question_requested"
        owner._question_tool_call_id = "c"
        desk.key = web_chat._identity("s", snap)
        desk.respond(desk.key, "answer", "再继续")
        assert calls[-1] == ("再继续", "s")
        # 私有会话的响应不经由宿主当前窗口，关闭页面不发送停止或自动许可。
        api.current = ""
        api.state = lambda sid: snap
        api.command = lambda action, **kw: calls.append((action, kw))
        desk.waiting["private"] = None
        snap["pending"]["type"] = "permission_requested"
        desk.key = web_chat._identity("private", snap)
        desk.respond(desk.key, "allow", "")
        assert calls[-1] == (
            "permission",
            dict(session_id="private", request_id="r", call_id="c", decision="allow", reason=""),
        )
        desk.close()
        assert len(calls) == 3
    finally:
        window.deleteLater()


def test_web_edited_file_and_refusal_are_distinct(monkeypatch):
    from drifox_zero import sdk

    for symbol in ("WebView", "register_chat_frontend"):
        monkeypatch.setattr(sdk, symbol, object, raising=False)
    adapter = ROOT / "plugins/system-skills/skills/ui-plugin-creator/assets/web_frontend/__init__.py"
    project = runpy.run_path(str(adapter))["_project"]
    messages = []
    for cid, decision in [("first", "已修改"), ("second", "Error: Permission denied by user. User feedback: 拒绝")]:
        args = dict(path="sonar.py", oldString="depth = 640", newString="depth = 980")
        messages.extend(
            [
                dict(role="user", content="修改"),
                dict(
                    role="assistant", tool_calls=[dict(id=cid, function=dict(name="edit", arguments=json.dumps(args)))]
                ),
                dict(role="tool", tool_call_id=cid, content=decision),
            ]
        )
    _, tools = project({"messages": messages}, False)
    assert [t["turn"] for t in tools] == [0, 1]
    assert tools[1]["status"] == "denied"
    assert "-depth = 640\n+depth = 980" in tools[0]["proposal"]
    assert tools[0]["kind"] == "edit" and tools[0]["path"] == "sonar.py"


def test_servo_multiple_assistant_segments_and_scoped_tools(tmp_path, monkeypatch, qapp):
    from types import SimpleNamespace
    from typing import Callable, cast
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QWidget
    from drifox_zero import sdk
    from plugins.qt_frontend.capabilities.web_chat import WebChat
    from plugins.qt_frontend.widgets.plugin_webview import WebView
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if not servo_host_path():
        pytest.skip("当前平台没有 Servo 宿主")
    monkeypatch.setattr(sdk, "WebView", WebView, raising=False)
    monkeypatch.setattr(sdk, "register_chat_frontend", object, raising=False)
    folder = tmp_path / "ui"
    shutil.copytree(ROOT / "plugins/system-skills/skills/ui-plugin-creator/assets/web_frontend", folder)
    body = (ROOT / "tests/ui/fixtures/web_frontend.html").read_text()
    # 有的页面会在整行和正文上同时标注 role。正文替换不能销毁外框或吞掉下一段。
    write(
        folder / "index.html",
        body.replace(
            "row.textContent=m.text;",
            """let article=document.createElement("div");
    article.dataset.role=m.role;
    article.textContent=m.text;
    row.appendChild(article);""",
        ),
    )
    state = dict(
        messages=[
            dict(role="user", content="第一问"),
            dict(
                role="assistant",
                content="**先读文件**",
                tool_calls=[dict(id="r", function=dict(name="read", arguments="{}"))],
            ),
            dict(role="tool", tool_call_id="r", content="原文"),
            dict(role="assistant", content="## 报告\n\n|键|值|\n|---|---|\n|深度|640|\n\n```py\nx=1\n```\n\n$E=mc^2$"),
            dict(role="user", content="第二问"),
            dict(
                role="assistant",
                tool_calls=[
                    dict(id="e", function=dict(name="edit", arguments=dict(path="file", oldString="a", newString="b")))
                ],
            ),
            dict(role="tool", tool_call_id="e", content="Error: Permission denied by user"),
            dict(role="assistant", content="保留 **640**"),
        ]
    )
    api = SimpleNamespace(
        current="",
        design={},
        design_name="",
        _closed=False,
        _active=None,
        events=lambda sid, fn: lambda: None,
        command=lambda *args, **kwargs: dict(session_id="test"),
        state=lambda sid="", query=None: [] if query == "sessions" else state,
    )
    api.web_chat = lambda view: WebChat(view, api)
    widget = QWidget()
    widget.resize(1080, 755)
    try:
        create = runpy.run_path(str(folder / "__init__.py"))["create"]
        view = create(widget, api)
        view.resize(widget.size())
        widget.show()
        observed = []
        for _ in range(75):
            cast(Callable, QTest.qWait)(110)
            view.page().runJavaScript(
                """(()=>{if(!document.documentElement.dataset.frontReady)return "";
            const count=sel=>document.querySelectorAll(sel).length;
            return JSON.stringify([count("article"),count("article .df-md"),count(".df-md strong"),count("table"),
              count("pre code"),count(".df-diff"),count(".katex"),
              Array.from(document.querySelectorAll("article")).map(e=>e.querySelector("[data-front-tools]>summary")?.textContent||"")])})()""",
                observed.append,
            )
            if any(observed):
                break
        assert any(observed)
        actual = json.loads(next(x for x in observed if x))
        assert actual[:7] == [5, 3, 2, 1, 1, 1, 1]
        assert "read" in actual[7][0] and "已拒绝" in actual[7][3]
        assert sum(bool(x) for x in actual[7]) == 2
    finally:
        widget.close()
        widget.deleteLater()
        cast(Callable, QTest.qWait)(120)
