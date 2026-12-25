"""系统 Bot 通过真实 UI 插件入口挂载。模型和数据均隔离。"""

import importlib
import json
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path

import pytest
from PyQt5.QtCore import QTimer,Qt
from PyQt5.QtWidgets import QApplication,QDialog,QWidget

from app.plugins.contracts.stream_sink import StreamEvent
from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

ROOT=Path(__file__).resolve().parents[2]/"plugins"/"system-bot"


@pytest.fixture
def bot(qtbot,tmp_path,monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR",str(tmp_path))
    reg=UIPluginRegistry.get_instance()
    assert reg.load_plugin("system-bot",ROOT)
    ui=sys.modules["ui_plugin_system_bot"]
    monkeypatch.setattr(ui.model,"resolve",lambda bot:{"模型名称":bot["name"]})
    monkeypatch.setattr(ui.model,"models",lambda:[])
    yield ui
    reg.unload_plugin("system-bot")


def test_native_tab(bot,qtbot):
    from app.widgets.tab_manager_window import TabManagerWindow,CHAT_TAB_ID

    TabManagerWindow._instance=None
    tm=TabManagerWindow.create_instance()
    try:
        tm.complete_construction()
        qtbot.addWidget(tm)
        tm.show()
        tm._sync_plugin_titlebar_tabs()
        reg=UIPluginRegistry.get_instance()
        tm.activate_registered_titlebar_tab("system-bot")
        panel=tm._tab_panel
        qtbot.waitUntil(lambda:panel.active_titlebar_list_id=="system-bot")
        chat=reg.get_floating_card_widget("system-bot")
        qtbot.waitUntil(chat.isVisible)
        sidebar=panel._titlebar_list_widgets["system-bot"]
        assert sidebar.c is chat.c
        assert sidebar.tree.topLevelItemCount()==2
        panel.set_collapsed(True)
        assert sidebar.compact and sidebar.isVisible()
        panel.set_collapsed(False)
        tm._on_titlebar_tab_clicked(CHAT_TAB_ID)
        qtbot.waitUntil(lambda:not chat.isVisible())
        assert not panel.active_titlebar_list_id
        tm.activate_registered_titlebar_tab("system-bot")
        qtbot.waitUntil(chat.isVisible)
    finally:
        reg=UIPluginRegistry.get_instance()
        reg.unload_plugin("system-bot")
        tm._sync_plugin_titlebar_tabs()
        TabManagerWindow._instance=None


def test_migration(bot,tmp_path):
    root=tmp_path/"plugin_data"/"pi-bot-lite"
    root.mkdir(parents=True)
    file=root/"team.json"
    admin=bot.store.new_bot("A",True)
    content=dict(bots=[admin],rooms=[dict(id="direct",kind="bot",members=[admin["id"]],log=[bot.store.line("User","历史")])],
                 jobs=[dict(status="running")],schedules=[dict(enabled=True)])
    old=json.dumps(content).encode()
    file.write_bytes(old)
    s=bot.store.Store(root.parent)
    assert not s.data["rooms"] and s.data["bots"][0]["chat"][0]["text"]=="历史"
    assert not s.data["schedules"][0]["enabled"]
    assert s.data["jobs"][0]["status"]=="interrupted"
    assert file.read_bytes()==old
    s.path.write_bytes(b"bad")
    with pytest.raises(OSError):
        s.save()
    with pytest.raises(ValueError):
        bot.store.Store(root.parent)
    assert s.path.read_bytes()==b"bad"


def test_dialogs(bot,qtbot):
    c=bot.controller()
    chat=bot.chat.Chat()
    qtbot.addWidget(chat)
    chat.show()
    def close():
        top=QApplication.activeModalWidget()
        assert isinstance(top,QDialog)
        top.reject()
    for fn in (lambda:bot.dialogs.edit(chat,c),lambda:bot.dialogs.edit(chat,c,group=True),
               lambda:bot.dialogs.search(chat,c),lambda:bot.dialogs.memory(chat,c,c.current),
               lambda:bot.dialogs.manage(chat,c),lambda:bot.management.task_dialog(chat,c)):
        QTimer.singleShot(20,close)
        fn()


def test_selection_and_cancel(bot,qtbot,monkeypatch):
    ready=threading.Event()
    def stream(*args):
        yield StreamEvent("content_delta",text="第一段")
        ready.wait(3)
        yield StreamEvent("content_delta",text="迟到")
    monkeypatch.setattr(bot.model,"stream",stream)
    c=bot.controller()
    a=c.current
    b=bot.store.new_bot("B")
    a["agentMode"]="agent"
    c.data["bots"].append(b)
    chat=bot.chat.Chat()
    qtbot.addWidget(chat)
    chat.show()
    chat.editor.setPlainText("提问")
    chat.send.click()
    qtbot.waitUntil(lambda:len(a["chat"])==2 and a["chat"][-1]["text"]=="第一段")
    assert chat.bubbles[a["chat"][-1]["id"]].content.toPlainText()=="第一段"
    assert not c.start(a,"重复发送")
    chat.editor.setPlainText("草稿")
    c.select(b)
    assert not chat.editor.toPlainText()
    chat.editor.setPlainText("B草稿")
    c.select(a)
    assert chat.editor.toPlainText()=="草稿"
    chat.send.click()
    ready.set()
    qtbot.wait(80)
    assert not c.active
    assert a["chat"][-2]["text"]=="第一段"
    assert not b["chat"] and c.data["jobs"][-1]["status"]=="stopped"
    assert "迟到" not in c.store.path.read_text()


@pytest.mark.parametrize("mode",["parallel","serial"])
def test_group_replies(bot,qtbot,monkeypatch,mode):
    c=bot.controller()
    members=[c.current,bot.store.new_bot("B")]
    c.data["bots"]=members
    group=dict(id="g",name="G",log=[],members=[b["id"] for b in members],adminId=members[0]["id"],
               executionMode=mode,replyMode="everyone")
    c.data["rooms"].append(group)
    calls=[]
    sync=threading.Barrier(2)
    def stream(config,history,*args):
        calls.append(len(history))
        if mode=="parallel":
            sync.wait(3)
        yield StreamEvent("content_delta",text=config["模型名称"])
    monkeypatch.setattr(bot.model,"stream",stream)
    assert c.start(group,"开始")
    qtbot.waitUntil(lambda:not c.active)
    assert calls==([2,2] if mode=="parallel" else [2,3])
    assert {m["text"] for m in group["log"][1:]}=={"Chief","B"}
    assert group["unread"]
    group["log"].clear()
    c.start(group,"@B 请回答")
    if mode=="parallel":
        sync.wait(3)
    qtbot.waitUntil(lambda:not c.active)
    assert len(group["log"])==2 and group["log"][1]["text"]=="B"


def test_planning_and_summary(bot,qtbot,monkeypatch):
    c=bot.controller()
    worker=bot.store.new_bot("B")
    c.data["bots"].append(worker)
    task={"botId":worker["id"],"task":"分工"}
    plan=json.dumps(dict(reply="收到",assignments=[task,task,dict(botId="missing",task="未知")]))
    answers=iter([plan,"执行","汇总"])
    def stream(*args):
        yield StreamEvent("content_delta",text=next(answers))
    monkeypatch.setattr(bot.model,"stream",stream)
    assert c.start(c.current,"提问")
    qtbot.waitUntil(lambda:not c.active)
    assert [m["text"] for m in c.current["chat"]]==["提问","收到","执行","汇总"]


def test_permissions_and_memory(bot,qtbot,monkeypatch,tmp_path):
    c=bot.controller()
    t=c.current
    t.update(files=True,workDir=str(tmp_path))
    c.data["memories"]["bot:"+t["id"]]=[dict(text="我的偏好",scope="own")]
    history=[]
    def stream(config,messages,*args):
        history.append(messages[0]["content"])
        if len(history)==1:
            yield StreamEvent("tool_call_begin",tool_call_id="call",index=0,name="create_file")
            yield StreamEvent("tool_args_delta",index=0,text='{"path":"test.txt","text":"ok"}')
        else:
            yield StreamEvent("content_delta",text="完成")
    monkeypatch.setattr(bot.model,"stream",stream)
    c.start(t,"写入")
    qtbot.waitUntil(lambda:bool(c.pending.get(t["id"])))
    assert not (tmp_path/"test.txt").exists()
    req=c.pending[t["id"]][0]
    c.answer(t["id"],req,True)
    qtbot.waitUntil(lambda:not c.active)
    assert (tmp_path/"test.txt").read_bytes()==b"ok"
    assert "我的偏好" in history[0] and len(history)==2
    with pytest.raises(ValueError):
        bot.model.workspace_path(tmp_path,"../no")


def test_schedule_and_template(bot,qtbot,monkeypatch):
    c=bot.controller()
    task=dict(id="1",targetId=c.current["id"],enabled=True,nextAt=1,when={"kind":"at"},prompt="定时")
    c.data["schedules"].append(task)
    monkeypatch.setattr(bot.model,"stream",lambda *a:iter([StreamEvent("content_delta",text="回复")]))
    c.due()
    qtbot.waitUntil(lambda:not c.active)
    c.due()
    assert task["status"]=="completed" and not task["enabled"]
    assert len(c.current["chat"])==2
    c.current.update(workDir="/private",files=True,memory="private")
    doc=c.store.template()
    assert "private" not in json.dumps(doc)
    other=c.store.import_team(doc)
    assert other["id"]!=c.current["id"] and not other["chat"] and not other.get("files")
    assert bot.store.next_due(dict(kind="daily",time="08:00"),datetime(2026,1,1,9))==int(datetime(2026,1,2,8).timestamp()*1000)


def test_openai_sse(bot,qtbot,monkeypatch):
    from app.plugins.registries.transport_registry import TransportRegistry
    from app.plugins.registries.serializer_registry import SerializerRegistry
    requests=[]
    release=threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.end_headers()
            for word in ("流式","回复"):
                body=json.dumps({"choices":[{"index":0,"delta":{"content":word}}]})
                self.wfile.write(f"data: {body}\n\n".encode())
                self.wfile.flush()
                release.wait(5)
            self.wfile.write(b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
    for reg,mod in ((TransportRegistry,"plugins.system-transports.transports.openai_chat"),
                    (SerializerRegistry,"plugins.system-serializers.serializers.openai")):
        instance=reg()
        importlib.import_module(mod).register(instance)
        monkeypatch.setattr(reg,"get_instance",staticmethod(lambda i=instance:i))
    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            cfg={"模型名称":"local","API_URL":f"http://127.0.0.1:{server.server_port}/v1"}
            monkeypatch.setattr(bot.model,"resolve",lambda b:cfg)
            c=bot.controller()
            c.start(c.current,"开始")
            qtbot.waitUntil(lambda:len(c.current["chat"])>=2 and bool(c.current["chat"][-1]["text"]),timeout=8000)
            assert c.current["chat"][-1]["text"]=="流式"
            assert c.active and requests[0]["stream"]
            release.set()
            qtbot.waitUntil(lambda:not c.active)
            assert c.current["chat"][-1]["text"]=="流式回复"
        finally:
            release.set()
            server.shutdown()
