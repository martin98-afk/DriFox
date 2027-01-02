"""自制桌面端的公开动作和真实嵌入面板。所有客户端只使用临时目录。"""

import json
from pathlib import Path
import runpy
from types import SimpleNamespace
from typing import Any

import pytest

from tools.eol_guard import write_text_keep_eol as write

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.ui


def test_desktop_actions_are_opt_in_and_detect_conflicts(monkeypatch):
    from plugins.qt_frontend import dependencies
    from plugins.qt_frontend.capabilities import ui_core
    from plugins.qt_frontend.capabilities.frontend_binding import _Connection

    item = SimpleNamespace(defaultValue=60, validator=SimpleNamespace(range=(0, 100)), restart=False)
    monkeypatch.setattr(dependencies, "base_settings", lambda: SimpleNamespace(ui_music_volume=item))
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: None)
    settings = {"ui_music_volume": 60, "llm_saved_providers": {"private": True}}

    def save(key, value):
        settings[key] = value
        return True

    ready = {"config.read": settings.get, "config.write": save}
    readonly = _Connection(ready, None, False, features=["config.read", "nonexistent"])
    assert [r["key"] for r in readonly.desktop("settings.list")] == ["ui_music_volume"]
    params = dict(key="ui_music_volume", expected=60, value=25)
    with pytest.raises(PermissionError):
        readonly.desktop("settings.set", **params)
    link = _Connection(ready, None, False, features=ready)
    with pytest.raises(ValueError):
        link.desktop("settings.set", key="llm_saved_providers", expected={}, value={})
    with pytest.raises(ValueError):
        link.desktop("settings.set", key="ui_music_volume", expected=60, value=101)
    assert link.desktop("settings.set", **params) == 25
    with pytest.raises(ValueError, match="重新读取"):
        link.desktop("settings.set", **params)
    link.retire()
    with pytest.raises(RuntimeError):
        link.desktop("settings.list")


def test_manual_decision_matches_all_identifiers(qapp, monkeypatch):
    from plugins.qt_frontend.capabilities import ui_core
    from plugins.qt_frontend.capabilities.active_session import session_approval
    from plugins.qt_frontend.capabilities.frontend_binding import _Connection

    decisions = []
    pending = {"call_id": "c", "type": "permission_requested", "name": "edit"}
    owner = SimpleNamespace(
        _current_session_id="s",
        _manual_permission_id="c",
        _pending_permission_id="c",
        backend=SimpleNamespace(
            selected_session_id="s", pending_interaction=lambda **kw: dict(pending, request_id="r", **kw)
        ),
    )

    def decide(**params):
        decisions.append(params)
        owner._manual_permission_id = ""
        return {"accepted": True}

    owner.backend.respond_interaction = decide
    monkeypatch.setattr(ui_core, "_window_active", lambda host: lambda: owner)
    ready = {"session.active": lambda *a, **kw: {"session_id": "s"}, "session.approval": session_approval(None, None)}
    link: Any = _Connection(ready, None, True, features=["session.approval"])
    assert link.state("s", query="pending")["name"] == "edit"
    for rid, cid in (("bad", "c"), ("r", "bad")):
        assert not link.command("permission", session_id="s", request_id=rid, call_id=cid, decision="allow")["accepted"]
    owner.backend.selected_session_id = "other"
    with pytest.raises(PermissionError):
        link.state("s", query="pending")
    owner.backend.selected_session_id = "s"
    assert not decisions
    args = dict(session_id="s", request_id="r", call_id="c", decision="deny", reason="不要改")
    assert link.command("permission", **args)["accepted"]
    assert not link.command("permission", **args)["accepted"]
    assert decisions == [dict(session_id="s", request_id="r", call_id="c", decision="deny", text="不要改", interaction_seq=None)]
    owner._question_tool_call_id = "q"
    pending.update(type="question_requested", call_id="q")
    assert link.command("answer", session_id="s", request_id="r", call_id="q", answer="继续")["accepted"]


def test_frontend_plugin_preferences(monkeypatch, tmp_path):
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.extension_host.contracts.plugin_config import PluginConfigField, PluginConfigSchema
    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
    from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
    from plugins.qt_frontend.capabilities.frontend_binding import _Connection

    fields = [
        PluginConfigField("enabled", "启用", type="bool", default=False),
        PluginConfigField("fps", "帧率", type="number", default="12", min=1, max=60),
        PluginConfigField("user", "隐藏", hidden=True),
        PluginConfigField("credential", "凭据", type="password"),
        PluginConfigField("source", "环境", env="ENV"),
        PluginConfigField("access", "访问令牌"),
        PluginConfigField("api_key", "标识"),
        PluginConfigField("duplicate", "隐藏", hidden=True),
        PluginConfigField("duplicate", "同名"),
    ]
    config = PluginConfigSchema("weather", "天气", fields)
    monkeypatch.setattr(PluginConfigRegistry.get_instance(), "_schemas", {"weather": config})
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    events = []
    monkeypatch.setattr(
        "plugins.extension_host.services.preferences.event_bus",
        lambda: SimpleNamespace(publish=lambda name, **kw: events.append(kw)),
    )
    ensure_registered("ui")
    caps = {"plugin.preferences"}
    pool = CapabilityRegistry.get_instance().build_pool(surface="ui", host=None, plugin="desk", declared=caps)
    link = _Connection(pool, None, False, features=caps)
    action = link.desktop
    listed = action("preferences.list", plugin="weather")
    assert [(row["key"], row["value"]) for row in listed] == [("enabled", False), ("fps", 12)]
    assert action("preferences.set", plugin="weather", key="enabled", expected=False, value=True)
    assert events[0]["key"] == "enabled"
    for key in ("user", "credential", "source", "access", "api_key", "duplicate", "missing", "enabled"):
        with pytest.raises(ValueError):
            action("preferences.set", plugin="weather", key=key, expected=False, value=True)
    assert len(events) == 1
    params = dict(plugin="weather", key="fps")
    assert action("preferences.set", **params, expected=12, value=24) == 24
    for old, new in [(24, 61), ("24", 25), (24, True)]:
        with pytest.raises(ValueError):
            action("preferences.set", **params, expected=old, value=new)
    # 另一写入者恰好在读取与事务之间提交，不能被旧表单覆盖。
    save = PluginConfigStore.set_values

    def race(store, plugin, values, **kwargs):
        assert save(store, plugin, {"fps": 30})
        return save(store, plugin, values, **kwargs)

    monkeypatch.setattr(PluginConfigStore, "set_values", race)
    with pytest.raises(ValueError, match="已变化"):
        action("preferences.set", **params, expected=24, value=25)
    assert action("preferences.list", plugin="weather")[1]["value"] == 30
    assert len(events) == 2

    def reload_schema(store, plugin, values, **kwargs):
        hidden = PluginConfigField("fps", "隐藏", type="number", hidden=True)
        PluginConfigRegistry.get_instance().register(PluginConfigSchema(plugin, "天气", [hidden]))
        return save(store, plugin, values, **kwargs)

    monkeypatch.setattr(PluginConfigStore, "set_values", reload_schema)
    with pytest.raises(ValueError, match="声明已变化"):
        action("preferences.set", **params, expected=30, value=31)
    assert action("preferences.list", plugin="weather") == []
    assert PluginConfigStore().get("weather", "fps") == "30"
    assert len(events) == 2


def test_real_web_desktop_settings_and_native_panels(tmp_path, monkeypatch):
    from drifox_zero import sdk
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if not servo_host_path():
        pytest.skip("当前平台没有 Servo 宿主")
    monkeypatch.setattr(sdk, "get_app_data_dir", lambda: tmp_path)
    run = runpy.run_path(str(ROOT / "plugins/system-skills/tools/plugin_workspace.py"))["_workspace"]
    args = dict(name="desk-lab", ui="web-frontend")
    assert run("create", **args).success
    draft = tmp_path / "plugin-drafts/desk-lab"
    path = draft / ".drifox-plugin/plugin.json"
    manifest = json.loads(path.read_bytes())
    manifest["capabilities"] += [
        "config.read",
        "config.write",
        "plugin.read",
        "plugin.entries",
        "ui.panels",
        "session.approval",
        "session.active",
        "session.library",
        "plugin.preferences",
    ]
    write(path, json.dumps(manifest))
    write(draft / "ui/actions.py", 'def register_actions(api):\n    return {"greet": lambda: "你好"}\n')
    body = (ROOT / "tests/ui/fixtures/web_frontend.html").read_text()
    script = """<div id="dock" style="position:fixed;left:225px;top:75px;width:750px;height:370px"></div>
    <aside style="position:fixed;left:8px;top:82px;height:85px;width:160px;overflow:auto">
      <div style="height:1300px"></div>
      <button id="far" onclick="this.textContent='到达'">跳转</button>
    </aside>
    <script>
    window.renderDecision = r=>{};
    const ctl=document.getElementById("star"),area=document.getElementById("dock");
    ctl.onclick=async()=>{
      try{
        const {call,mount,unmount}=window.drifox;
        const panels=await call("panels.list");
        if(panels.filter(p=>p.kind==="settings").length<9)throw Error("设置缺失");
        const rows=await call("settings.list");
        const row=rows.find(f=>f.key==="ui_compact_tool_area");
        const saved=await call("settings.set",{key:row.key,expected:row.value,value:!row.value});
        if(saved!==!row.value)throw Error("保存失败");
        if(!(await call("plugins.list")).length || !(await call("plugin.entries.entries")).length)throw Error("没有插件");
        const prefs={plugin:"system-context"};
        const percent=(await call("preferences.list",prefs)).find(r=>r.key==="codex_effective_percent");
        if(typeof percent.value!=="number")throw Error("数值类型不一致");
        const changed=await call("preferences.set",{...prefs,key:percent.key,expected:percent.value,value:87});
        if(changed!==87)throw Error("配置读回类型错误");
        await mount(area,"settings:common");
        await unmount(area);
        await mount(area,"settings-card:system-context:system-context-config");
        ctl.textContent="配置已打开";
      }catch(e){ctl.textContent=String(e)}
    };
    const again=document.createElement("button");
    again.id="again";
    again.style.cssText="position:fixed;right:10px;bottom:40px";
    again.textContent="换个插件";
    document.body.appendChild(again);
    again.onclick=async()=>{
      try{
        const {call,mount}=window.drifox;
        await mount(area,"card:plugin-hub");
        area.style.display="none";
        await new Promise(resolve=>setTimeout(resolve,300));
        area.style.display="block";
        ctl.textContent=(await call("custom.greet"))+"桌面";
      }catch(e){ctl.textContent=String(e)}
    };
    </script>"""
    write(draft / "ui/index.html", body.replace("</body>", script + "</body>"))
    result = run(
        "trial",
        **args,
        steps=[
            dict(action="click", target="far"),
            dict(action="contains", target="far", text="到达"),
            dict(action="click", target="star"),
            dict(action="contains", target="star", text="配置已打开"),
            dict(action="panel", target="settings-card:system-context:system-context-config"),
            dict(action="click", target="again"),
            dict(action="contains", target="star", text="你好桌面"),
            dict(action="panel", target="card:plugin-hub"),
        ],
    )
    assert result.success, result.error


def test_servo_custom_interface_without_standard_chat_elements(tmp_path, monkeypatch, qapp):
    import shutil
    from typing import Callable, cast
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QWidget
    from drifox_zero import sdk
    from plugins.qt_frontend.capabilities.frontend_binding import _Connection
    from plugins.qt_frontend.widgets.plugin_webview import WebView
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if not servo_host_path():
        pytest.skip("当前平台没有 Servo 宿主")
    monkeypatch.setattr(sdk, "WebView", WebView, raising=False)
    monkeypatch.setattr(sdk, "register_chat_frontend", object, raising=False)
    folder = tmp_path / "ui"
    shutil.copytree(ROOT / "plugins/system-skills/skills/ui-plugin-creator/assets/web_frontend", folder)
    write(
        folder / "index.html",
        """<!doctype html><html><body><main></main><output></output><script>
    window.drifoxManual=true;
    window.renderChat=state=>document.querySelector("main").textContent=state.id+" "+state.messages[0].text;
    window.addEventListener("drifox-ready",async()=>{
      const output=document.querySelector("output");
      try {
        const {call}=window.drifox;
        const info=await call("describe");
        if(!info.actions.includes("session.send")) throw Error("无发送操作");
        try {
          await call("session.send",{session_id:"stale",text:"错误的会话"});
          throw Error("不应发送");
        } catch(e) { if(!String(e).includes("当前 session_id"))throw e; }
        const reply=await call("session.send",{session_id:"only",text:"自绘操作"});
        output.textContent=reply.accepted?"已发送":"失败";
      } catch(e) { output.textContent=String(e); }
    });
    </script></body></html>""",
    )
    sent = []

    def command(action, **kw):
        if action == "open":
            return {"session_id": "only"}
        sent.append((action, kw))
        return {"accepted": True}

    api = _Connection(
        {
            "session.state": lambda sid, query: (
                [] if query == "sessions" else {"messages": [dict(role="user", content="自制桌面")]}
            ),
            "session.command": command,
            "session.events": lambda sid, fn: lambda: None,
        },
        lambda: None,
        False,
    )
    widget = QWidget()
    try:
        view = runpy.run_path(str(folder / "__init__.py"))["create"](widget, api)
        widget.resize(860, 680)
        view.resize(widget.size())
        widget.show()
        observed = []
        for _ in range(75):
            cast(Callable, QTest.qWait)(100)
            view.page().runJavaScript(
                """(()=>{const msg=document.querySelector("output")?.textContent;
              if(!msg||!document.documentElement.dataset.frontReady)return "";
              return JSON.stringify([document.querySelector("main").textContent,msg,
                document.querySelectorAll("button,textarea,[data-role]").length])})()""",
                observed.append,
            )
            if any(observed):
                break
        assert any(observed)
        assert json.loads(next(v for v in observed if v)) == ["only 自制桌面", "已发送", 0]
        assert len(sent) == 1 and sent[0][0] == "send"
        assert sent[0][1]["session_id"] == "only" and sent[0][1]["text"] == "自绘操作"
    finally:
        api.retire()
        widget.close()
        widget.deleteLater()
        cast(Callable, QTest.qWait)(100)
