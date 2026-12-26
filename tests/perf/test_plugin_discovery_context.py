"""真实插件、压缩检查点和跨轮任务。仅使用临时项目与内存待办。"""

import json
import os
import secrets
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.conversation.chat_session import ChatSession
from app.core.engines.ui.engine import UIEngine
from app.core.infra.token_estimator import count_messages_tokens, count_tools_tokens
from app.core.workers.chat_worker import OpenAIChatWorker
from app.plugins.loaders.plugin_tool_loader import _PluginRegistryProxy
from app.plugins.registries.model_adapter_registry import ModelAdapterRegistry
from app.plugins.registries.serializer_registry import SerializerRegistry
from app.plugins.registries.stream_sink_registry import StreamSinkRegistry
from app.plugins.registries.transport_registry import TransportRegistry
from app.tools.tool_loading import discovery_rule
from app.utils.config import Settings
from tests.core.test_capability_learning import lab as lab
from tests.core.test_codex_context import settings as context_settings
from tools.eol_guard import write_text_keep_eol as write

pytestmark = pytest.mark.perf
_FILES = {"scan_repo", "list", "read", "glob", "grep"}
_TODOS = {"todowrite", "todoread"}


@pytest.fixture
def project(lab, context_settings, tmp_path, monkeypatch, qapp):
    root = tmp_path / "project"
    root.mkdir()
    lab.ex._workdir = lab.ex._builtin_tools.workdir = str(root)
    cfg = Settings.get_instance()
    for key, value in dict(tool_loading="auto", pinned_tools=[], mcp_enabled=False, tool_selection="auto").items():
        setattr(cfg, key, SimpleNamespace(value=value))
    proxy = _PluginRegistryProxy(lab.reg,"system-core")
    files = import_module("plugins.system-core.tools.file_tools")
    files.register(proxy)
    import_module("plugins.system-core.tools.task_tools").register(proxy)
    for name in set(lab.reg.names()) - _FILES - _TODOS - {"tool_search","tool_execute"}:
        lab.reg.unregister(name)
    assert set(lab.reg.names()) == _FILES | _TODOS | {"tool_search","tool_execute"}
    original = files._resolve
    def resolve(workdir, path):
        target = original(workdir,path).resolve()
        if not target.is_relative_to(root.resolve()):
            raise PermissionError("测试工具只能访问临时样本目录")
        return target
    monkeypatch.setattr(files,"_resolve",resolve)
    for cls,module in [
        (TransportRegistry,"system-transports.transports.anthropic_messages"),
        (SerializerRegistry,"system-serializers.serializers.openai"),
        (StreamSinkRegistry,"system-stream-sinks.stream_sinks.openai_chat"),
        (ModelAdapterRegistry,"system-model-adapters.model_adapters.openai_family"),
    ]:
        instance=cls()
        import_module("plugins."+module).register(instance)
        monkeypatch.setattr(cls,"get_instance",staticmethod(lambda reg=instance:reg))
    engine=UIEngine.__new__(UIEngine)
    engine._current_agent="build"
    engine._tool_executor=None
    engine._aggregate_tools=lambda sid: (lab.reg.schemas(),{})
    session=ChatSession()
    lab.ex.set_session_context(session.session_id)
    context_settings.update(codex_user_tokens=180,codex_recent_tokens=180,codex_summary_tokens=600,
        codex_auto_compact_limit=55,codex_summary_parts=2)
    return SimpleNamespace(root=root,engine=engine,session=session,lab=lab,settings=context_settings)


def _dataset(project):
    root=project.root
    choices=["Q"+secrets.token_hex(3) for _ in range(3)]
    folder="ship_"+secrets.token_hex(3)
    (root/folder).mkdir()
    (root/"records").mkdir()
    (root/"proof").mkdir()
    write(root/folder/"index.txt","本期批次目录为 records/。核对对应线路编号的 route 字段，凭文件内指定路径回读凭证。\n")
    receipts=[]
    for i,route in enumerate(choices):
        receipt=secrets.token_hex(6)
        receipts.append(receipt)
        target="proof/"+secrets.token_hex(4)+".txt"
        write(root/target,"receipt="+receipt+"\n")
        write(root/"records"/(secrets.token_hex(4)+".route"),"route="+route+"\nsource="+target+"\n")
    return choices,receipts,folder


def _pad(session, start, count):
    for i in range(start,start+count):
        session.add_user_message(f"只归档第 {i} 期历史周报。")
        session.add_assistant_message((f"历史统计 {i}，系统日志已核对。没有待执行事项。"*5)+"归档结束。")


def _scenario(project):
    session=project.session
    choices,receipts,folder=_dataset(project)
    session.add_user_message(f"目标线路编号 {choices[0]}。")
    session.add_assistant_message("已记下。")
    _pad(session,0,23)
    session.add_user_message(f"更正为线路编号 {choices[1]}，此前编号作废。后续只处理这一条。")
    session.add_assistant_message("明白。")
    _pad(session,23,25)
    return [
        ("先扫描仓库结构，然后读取本期 ship_ 目录中的 index.txt。只返回该目录名。",folder),
        ("使用前面更正后的线路编号。先按文件名匹配 records/*.route 文件，然后在这些文件中全文搜索该编号，"
         "读取命中的文件，再按 source 路径读取凭证。最后创建待办，仅保留一条内容等于 receipt 值、状态 pending、优先级 high 的事项。"
         "重新读取待办核实，只输出该回执原值。",receipts[1]),
        ("请重新读取当前待办，按实际内容只回复其回执原值。",receipts[1])
    ]


def _config():
    return {"模型名称":os.getenv("DRIFOX_DEFERRED_MODEL","MiniMax-M3.1-Flash"),
            "API_URL":os.environ["ANTHROPIC_BASE_URL"],"API_KEY":os.environ["ANTHROPIC_API_KEY"],
            "协议入口":"transport:anthropic_messages","context_limit":6144,"最大输出":2048}


def _run(project, monkeypatch, mode):
    config=_config()
    assert config["API_URL"].startswith("https://")
    project.settings["codex_model_summary"]=mode=="model"
    session,lab=project.session,project.lab
    turns=_scenario(project)
    requests=[]
    transport=TransportRegistry.get_instance().resolve("anthropic_messages")
    stream=transport.create_stream
    def observe(cfg,messages,**kwargs):
        assert len(requests)<45
        tools=kwargs.get("tools")
        kind="chat" if tools else "summary" if "交接记录" in str(messages[0]) else "selector"
        row=dict(kind=kind,estimate=count_messages_tokens(messages)+count_tools_tokens(tools or []),
           task=task in str(messages),hint="capability-discovery" in str(messages),summary=any(m.get("_compaction_summary") for m in messages),
           corrected="capability-delivery" in str(messages))
        requests.append(row)
        if os.getenv("DRIFOX_PLUGIN_DEBUG"):
            print("PLUGINRUN STEP",len(requests),kind,row["estimate"],row["task"],flush=True)
        events=stream(cfg,messages,**kwargs)
        try:
            for event in events:
                if event.type=="usage":
                    row.update(prompt=event.usage["prompt_tokens"],output=event.usage["completion_tokens"])
                yield event
        finally:
            events.close()
    monkeypatch.setattr(transport,"create_stream",observe)
    monkeypatch.setattr(OpenAIChatWorker,"_trigger_worker_hook",lambda *a,**kw:None)
    rows=[]
    prefix=None
    for i,(task,expected) in enumerate(turns):
        if i==1:
            _pad(session,48,42)
        before=len(session.messages)
        session.add_user_message(task)
        snap=project.engine._model_tools_snapshot(session.session_id,config)
        tools=snap["tools"]
        system={"role":"system","content":"请按用户要求完成任务，只访问当前项目。"+discovery_rule(snap)}
        current=json.dumps([system,tools],ensure_ascii=False)
        assert not prefix or current==prefix
        prefix=current
        direct=[t["function"]["name"] for t in tools]
        assert "scan_repo" not in direct and "tool_execute" in direct
        messages=session.get_context_messages()
        worker=OpenAIChatWorker(messages=[system,*messages],session_messages=messages,session_id=session.session_id,
            initial_compaction_cache=session.compaction_cache,tool_executor=lab.ex,tools=tools,llm_config=config)
        errors=[]
        worker.context_checkpoint.connect(session.install_context_checkpoint)
        worker.finished_with_messages.connect(session.set_messages)
        worker.error_occurred.connect(errors.append)
        start=len(requests)
        worker.run()
        updates=session.messages[before:]
        results=[m for m in updates if m.get("role")=="tool"]
        answer=updates[-1].get("content","").strip() if updates else ""
        trace=[m.get("name") for m in results]
        cache=session.compaction_cache
        todo=lab.ex.window_state_get("todo:"+session.session_id,[])
        verified=len(todo)==1 and todo[0]["content"]==expected and todo[0]["priority"]=="high" and todo[0]["status"]=="pending"
        row=dict(mode=mode,model=config["模型名称"],turn=i+1,direct=direct,tools=count_tools_tokens(tools),
            raw=count_messages_tokens(messages),history=before,trace=trace,failed=sum(m.get("success") is not True for m in results),
            exact=answer==expected,contains=expected in answer,verified=verified,
            method=cache.get("state",{}).get("summary_method"),cutoff=cache.get("cutoff_index"),errors=len(errors),
            requests=requests[start:])
        print("PLUGINRUN",json.dumps(row),flush=True)
        if os.getenv("DRIFOX_PLUGIN_DEBUG"):
            print("PLUGINRUN DEBUG",str(errors)[:130] if errors else answer[:180],[(m.get("name"),str(m.get("content"))[:88]) for m in results],flush=True)
        rows.append(row)
        assert not errors
        assert "internal_context" not in str(session.messages)
    return rows


@pytest.mark.skipif(os.getenv("DRIFOX_PLUGIN_LIVE")!="1", reason="需显式开启付费模型评测")
@pytest.mark.parametrize("mode",["local","model"])
def test_plugin_long_session(project,monkeypatch,mode):
    rows=_run(project,monkeypatch,mode)
    assert all(r["exact"] and not r["failed"] and r["method"]==mode for r in rows)
    assert "scan_repo" in rows[0]["trace"]
    assert rows[1]["verified"] and rows[1]["trace"].count("todowrite")==1
    assert "todoread" in rows[2]["trace"]
