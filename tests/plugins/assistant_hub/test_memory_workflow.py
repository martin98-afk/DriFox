"""真实助手、工具和磁盘间的跨轮记忆契约，全程使用临时数据目录。"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from plugins.assistant_hub.assistant_manager import AssistantManager
from plugins.assistant_hub.hooks import inject_assistant
from plugins.assistant_hub.tools import memory_tools


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.setattr(AssistantManager, "_instance", None)
    monkeypatch.setattr(AssistantManager, "_session_map", {})
    monkeypatch.setattr(AssistantManager, "_session_overrides", {})
    mgr = AssistantManager.get_instance(root_dir=str(tmp_path / "hub"))
    for module in (memory_tools, inject_assistant):
        monkeypatch.setattr(module, "_get_manager", lambda: mgr)
    ctx = {"session_id": "s1", "workdir": str(tmp_path / "project")}
    return mgr, mgr.active_id(), ctx


def base(ctx, scope):
    result = memory_tools._read_impl(ctx, scope=scope)
    assert result.success, result.error
    return result.content.rsplit("(base: ", 1)[1].rstrip(")")


def test_default_append_and_concurrent_retries(memory):
    mgr, aid, ctx = memory
    write = memory_tools._write_impl
    assert write(ctx, scope="project", content="保留原约定").success
    assert write(ctx, scope="project", content="补充新约定").success
    assert "保留原约定" in mgr.read_project_memory(aid, ctx["workdir"])

    def attempt(_):
        return [
            write(ctx, scope="global", section="工具与环境", content="不要重复写入"),
            write(ctx, scope="project", content="补充新约定"),
            write(ctx, scope="daily", content="验证已完成", summary="回归通过"),
        ]

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(attempt, range(10)))
    assert all(r.success for batch in results for r in batch)
    assert mgr.read_global_memory(aid).count("不要重复写入") == 1
    assert mgr.read_project_memory(aid, ctx["workdir"]).count("补充新约定") == 1
    assert mgr.read_daily(aid, ctx["workdir"]).count("验证已完成") == 1


def test_replace_moves_corrects_and_preserves_identity(memory):
    mgr, aid, ctx = memory
    entry_id = mgr.append_memory_entry(aid, "工具与环境", "历史结论")["id"]
    mgr.apply_memory_plan(aid, [{"op": "pin", "id": entry_id, "pinned": True}])
    args = dict(scope="global", mode="replace", content=f"## 工程方法论\n- [{entry_id}] 修正结论")
    write = memory_tools._write_impl
    assert not write(ctx, **args).success
    args["base"] = base(ctx, "global")
    assert write(ctx, **args, dry_run=True).success
    assert "修正结论" not in mgr.read_global_memory(aid)
    assert write(ctx, **args).success
    item = mgr.memory_state(aid)["entries"][entry_id]
    assert item["active"]["section"] == "工程方法论"
    assert item["active"]["text"] == "修正结论"
    assert item["active"]["pinned"]
    assert item["versions"][-1]["text"] == "历史结论"
    assert not write(ctx, **args).success
    assert not write(ctx, scope="global", mode="merge", ids=[entry_id, entry_id], content="重复合并").success


def test_freeform_dry_run_and_replacement(memory):
    mgr, aid, ctx = memory
    mgr.set_memory_sections(aid, [])
    write = memory_tools._write_impl
    args = dict(scope="global", mode="replace", content="## 约定\n- 保留数字 123\n- 保留数字 123")
    assert write(ctx, **args, dry_run=True).success
    assert not mgr.memory_state(aid)["entries"]
    assert write(ctx, **args, base=base(ctx, "global")).success
    assert mgr.read_global_memory(aid).count("保留数字 123") == 1
    assert "## 约定" in mgr.read_global_memory(aid)
    assert not write(ctx, scope="daily", content="勿写", dry_run=True).success
    assert not mgr.read_daily(aid, ctx["workdir"])


def test_global_budget_and_invalid_writes_are_atomic(memory):
    mgr, aid, ctx = memory
    mgr.get(aid).global_memory_max_chars = 50
    entry_id = mgr.append_memory_entry(aid, "工具与环境", "原始条目")["id"]
    write = memory_tools._write_impl
    for changes in (
        dict(mode="update", id=entry_id, content="长" * 60),
        dict(mode="update", id=entry_id, content="新", section="不存在"),
        dict(mode="plan", plan=[{"op": "update", "id": entry_id, "content": "长" * 60}]),
        dict(mode="replace", content="## 工具与环境\n- " + "长" * 60, dry_run=True),
        dict(mode="replace", content="## 工具与环境\n丢失列表前缀", confirm=True, base=base(ctx, "global")),
    ):
        result = write(ctx, scope="global", **changes)
        assert not result.success, result.content
    assert mgr.memory_state(aid)["entries"][entry_id]["active"]["text"] == "原始条目"


def test_project_precise_correction_and_stale_base(memory):
    mgr, aid, ctx = memory
    write = memory_tools._write_impl
    raw = "## 构建\n- 使用旧参数\n## 测试\n- 保留此行"
    assert write(ctx, scope="project", content=raw).success
    args = dict(scope="project", mode="patch", before="使用旧参数", content="使用新参数", base=base(ctx, "project"))
    assert write(ctx, **args).success
    assert not write(ctx, **args).success
    assert mgr.read_project_memory(aid, ctx["workdir"]).strip() == raw.replace("旧", "新")
    assert not write(ctx, **dict(args, before="##", base=base(ctx, "project"))).success
    assert not write(ctx, scope="project", mode="replace", content="意外覆盖").success
    snapshot = mgr.memory_snapshots(aid, "project", ctx["workdir"])[0]
    assert mgr.read_memory_snapshot(aid, "project", snapshot["file"], ctx["workdir"]).strip() == raw


def test_snapshot_tracks_unrendered_changes_and_rejects_missing(memory):
    mgr, aid, ctx = memory
    entry_id = mgr.append_memory_entry(aid, "工具与环境", "第一版")["id"]
    mgr.read_global_memory(aid)
    mgr.update_memory_entry(aid, entry_id, "第二版")
    name = mgr.snapshot_memory(aid, "global")["file"]
    assert "第二版" in mgr.read_memory_snapshot(aid, "global", name)
    assert not mgr.restore_memory_snapshot(aid, "global", "19000101-000000.md")["ok"]
    assert "第二版" in mgr.read_global_memory(aid)


def test_daily_archive_and_new_tail_are_one_timeline(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    day = "2021-01-03"
    mgr.append_daily(aid, wd, "归档原文", date=day)
    mgr.mark_daily_distilled(aid, wd, day)
    mgr.append_daily(aid, wd, "新增验证\n\n结论依旧", date=day, summary="复核")
    assert len(mgr.list_daily(aid, wd)) == 1
    before = mgr.read_daily_paged(aid, wd, day)
    assert before["total"] == 2 and not before["distilled"]
    assert before["content"].index("归档原文") < before["content"].index("新增验证")
    assert mgr.mark_daily_distilled(aid, wd, day)["ok"]
    assert mgr.read_daily_paged(aid, wd, day)["content"] == before["content"]
    assert not mgr._core_store().is_date_name("2025-02-29")


def pre_context(ctx, message):
    return {
        "current_role": "primary",
        "session_id": ctx["session_id"],
        "project_root": ctx["workdir"],
        "message": message,
    }


def ask(ctx, message):
    return inject_assistant.on_pre_user("PreUserMessage", pre_context(ctx, message))


def start(ctx):
    return inject_assistant.on_session_start("SessionStart", pre_context(ctx, ""))


def test_cross_layer_search_traceability_and_scope(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    other = wd + "_other"
    eid = mgr.append_memory_entry(aid, "工具与环境", "ServoView 用离屏测试对比首帧")["id"]
    mgr.write_project_memory(aid, wd, "## 渲染\n- ServoView 按当前视口裁剪")
    mgr.write_project_memory(aid, other, "ServoView 禁止泄漏到另一个项目")
    mgr.append_daily(aid, other, "ServoView 另一个项目日志")
    mgr.append_daily(aid, wd, "ServoView 冷启动 48ms", "2021-05-01", "WARNING", "首帧复测")
    mgr.mark_daily_distilled(aid, wd, "2021-05-01")
    mgr.append_daily(aid, wd, "无关任务已完成")
    read = memory_tools._read_impl
    hits = read(ctx, scope="recall", search="servoview")
    assert hits.success and eid in hits.content and "project L2" in hits.content
    assert "daily 2021-05-01 #1 p1 已归档 WARNING" in hits.content
    assert "48ms" in hits.content and "首帧复测" in hits.content
    assert "另一个项目" not in hits.content and "无关任务" not in hits.content
    assert "48ms" not in read({}, scope="recall", search="ServoView").content
    assert "48ms" not in read(dict(ctx, workdir=other), scope="recall", search="ServoView").content
    assert "48ms" in read(ctx, search="冷启动").content
    assert not read(ctx, scope="recall").success


def test_snapshot_dedup_override_and_corrections(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    eid = mgr.append_memory_entry(aid, "工具与环境", "滚动合成采用老办法")["id"]
    mgr.write_project_memory(aid, wd, "## 性能\n- 滚动合成验收看实机")
    mgr.append_daily(aid, wd, "滚动合成旧实验 37ms")
    prompt = mgr.memory_system_block(aid, wd)
    snapshot = start(ctx)
    assert "老办法" in snapshot and "看实机" in snapshot
    assert not ask(ctx, "滚动合成如何验收")
    question = "上次滚动合成的旧实验是多少"
    result = ask(ctx, question)
    assert "37ms" in result and "老办法" not in result and "看实机" not in result
    assert not ask(ctx, question)
    mgr.update_memory_entry(aid, eid, "滚动合成改用新方法")
    changed = ask(ctx, "检查滚动合成")
    assert "旧版已失效" in changed and "新方法" in changed and "37ms" not in changed
    mgr.delete_memory_entry_by_id(aid, eid)
    removed = ask(ctx, "检查滚动合成")
    assert eid in removed and "旧版已失效" in removed and "新方法" not in removed
    mgr.write_project_memory(aid, wd, "- 滚动合成改为分屏验证")
    assert "分屏验证" in ask(ctx, "检查滚动合成")
    assert mgr.memory_system_block(aid, wd) == prompt
    other = mgr.create("新助手")
    mgr.write_project_memory(other.id, wd, "滚动合成另一个助手的专用资料")
    assert "专用资料" in ask(ctx, "@新助手 滚动合成")
    assert "专用资料" in memory_tools._read_impl(ctx, scope="project").content
    mgr.set_session_override(ctx["session_id"], "")
    assert "专用资料" not in memory_tools._read_impl(ctx, scope="project").content


def test_supplement_omitted_records_and_filter_noise(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.append_memory_entry(aid, "工具与环境", "只对极光传输层使用分段验证")
    mgr.get(aid).global_memory_max_chars = 15
    mgr.get(aid).project_memory_max_chars = 80
    mgr.write_project_memory(aid, wd, "## 工程背景\n" + "甲" * 55 + "\n## 复测\n- 静默卸载需等待索引释放")
    snapshot = start(ctx)
    assert "极光传输层" not in snapshot and "需等待" not in snapshot
    assert "分段验证" in ask(ctx, "极光传输层怎么测")
    assert "需等待" in ask(ctx, "静默卸载又失败了")
    assert not ask(ctx, "谢谢你，继续")
    assert not ask(ctx, "现在我们继续处理这个项目的问题")
    assert not ask(ctx, "帮我看看完全无关的珊瑚礁")
    mgr.get(aid).memory_enabled = False
    assert not ask(dict(ctx, session_id="s2"), "极光传输层")
    assert not start(ctx)
    assert "分段验证" not in memory_tools._read_impl(ctx, scope="recall", search="极光传输层").content


def test_recent_logs_bounded_and_manual_lookup_reaches_archive(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.append_daily(aid, wd, "星历推算失败要检查闰年", "2010-02-01")
    mgr.mark_daily_distilled(aid, wd, "2010-02-01")
    for day in range(1, 32):
        mgr.append_daily(aid, wd, "光纤校准" + "记" * 300 + f"批次{day}", f"2023-01-{day:02d}")
    assert not ask(ctx, "星历推算怎么复现")
    assert "闰年" in mgr.recall_memory(aid, wd, "星历推算")
    hits = ask(ctx, "光纤校准上次结果")
    assert len(hits) <= 800 and "2023-01-31" in hits
    assert not ask(ctx, "光纤校准上次结果")
    mgr.append_daily(aid, wd, "光纤校准完成，修复了偏移量")
    assert "修复了偏移量" in ask(ctx, "光纤校准上次结果")
    assert "修复了偏移量" in ask(dict(ctx, session_id="s2"), "光纤校准上次结果")
    start(ctx)
    assert "修复了偏移量" in ask(ctx, "光纤校准上次结果")


def test_host_registry_to_hook_message(tmp_path, monkeypatch):
    import json
    import sys
    from pathlib import Path

    from app.core.conversation.backend import _inject_hook_to_session
    from app.core.conversation.chat_session import ChatSession
    from app.core.hooks.hook_manager import Hook, HookWorker
    from app.plugins.loaders.plugin_tool_loader import _run_register
    from app.tools.registry import ToolRegistry

    # HookWorker 与插件工具按路径各自加载。交给实际桥接模块创建共享 manager。
    monkeypatch.delitem(sys.modules, "assistant_hub_manager", raising=False)
    mod = inject_assistant._ensure_manager_module()
    mod.AssistantManager.get_instance(root_dir=str(tmp_path / "hub"))
    session = ChatSession()
    ctx = {"session_id": session.session_id, "workdir": str(tmp_path / "project")}
    registry = ToolRegistry()
    path = Path(memory_tools.__file__)
    names = _run_register(registry, "assistant_hub", path, path.parents[2], {})
    assert {"memory_read", "memory_write"} <= names
    read = registry.get("memory_read")
    assert "recall" in read.schema["function"]["parameters"]["properties"]["scope"]["description"]
    write = registry.get("memory_write").impl
    assert write(ctx, scope="daily", content="loader_error 由路径拼写导致，使用绝对路径修复").success
    assert "绝对路径" in read.impl(ctx, scope="recall", search="loader_error").content
    hooks_file = Path(inject_assistant.__file__).with_name("hooks.json")
    groups = json.loads(hooks_file.read_text(encoding="utf-8"))["hooks"]["PreUserMessage"]
    hook = next(h for group in groups for h in group["hooks"] if h["function"].endswith(":on_pre_user"))
    assert hook["add_output_to_context"]
    worker = HookWorker.__new__(HookWorker)
    worker.hook = Hook(type="python", function=hook["function"], config_file=str(hooks_file))
    worker.event_name = "PreUserMessage"
    context = pre_context(ctx, "之前 LOADER_ERROR 是如何修复的")
    worker.context = dict(context, current_role="subagent")
    assert worker._execute_python() == ("", True)
    worker.context = context
    output, ok = worker._execute_python()
    assert ok and "绝对路径" in output
    _inject_hook_to_session(session, worker.event_name, output, hook["statusMessage"])
    assert "绝对路径" in session.messages[-1]["content"]
    assert session.messages[-1]["_hook_event"] == "PreUserMessage"
    assert worker._execute_python() == ("", True)


def test_review_complete_current_pages_before_archiving(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    day = "2021-06-02"
    read, write = memory_tools._read_impl, memory_tools._write_impl
    mark = dict(scope="daily", mark_distilled=True)
    for i in range(21):
        mgr.append_daily(aid, wd, f"第{i}项验证", day)
    assert not write(ctx, scope="daily", content="本日结论").success
    assert read(ctx, scope="daily", date=day, summary_only=True).success
    assert "page=1" in write(ctx, **mark).error
    assert "第19项" in read(ctx, scope="daily", date=day).content
    assert "page=2" in write(ctx, **mark).error
    assert "第20项" in read(ctx, scope="daily", date=day, page=2).content
    assert not write(dict(ctx, session_id="unrelated"), **mark).success
    mgr.append_daily(aid, wd, "用户纠正，星历换算按自然日校验", day)
    assert "page=1" in write(ctx, **mark).error
    assert "第19项" in read(ctx, scope="daily", date=day).content
    assert "按自然日校验" in read(ctx, scope="daily", date=day, page=2).content
    assert write(ctx, scope="project", section="星历换算", content="- 星历换算按自然日校验").success
    assert write(ctx, **mark).success
    assert write(ctx, scope="daily", content="本日结论").success
    assert "按自然日校验" in start(dict(ctx, session_id="new"))
    assert "按自然日校验" not in start(dict(ctx, session_id="other-project", workdir=wd + "_other"))
    assert "已蒸馏" in read(ctx, scope="daily", date=day).content


def test_distill_marks_exactly_one_batch(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    read, write = memory_tools._read_impl, memory_tools._write_impl
    for i in range(1, 10):
        day = f"2021-05-{i:02d}"
        mgr.append_daily(aid, wd, f"当天任务{i}", day)
        assert read(ctx, scope="daily", date=day).success
    blocked = write(ctx, scope="daily", content="本日结论")
    assert not blocked.success and "2021-05-07" in blocked.error and "2021-05-08" not in blocked.error
    result = write(ctx, scope="daily", mark_distilled=True)
    assert "还有 2 天" in result.content
    assert mgr.undistilled_daily_before(aid, wd) == ["2021-05-08", "2021-05-09"]
    assert write(ctx, scope="daily", mark_distilled=True).success
    assert write(ctx, scope="daily", content="本日结论").success


def test_paginate_project_and_patch_preserves_file_layout(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.get(aid).project_memory_max_chars = 512
    store = mgr._core_store()
    path = store.project_memory_path(wd, aid)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = "\r\n## 模块\r\n" + "甲" * 550 + "\r\n- 更正旧参数\r\n\r\n"
    path.write_bytes(raw.encode("utf-8"))
    read = memory_tools._read_impl
    first = read(ctx, scope="project")
    assert "page=2" in first.content and "更正旧参数" not in first.content
    assert "更正旧参数" in read(ctx, scope="project", page=2).content
    result = memory_tools._write_impl(
        ctx, scope="project", mode="patch", before="更正旧参数", content="新参数", base=base(ctx, "project")
    )
    assert result.success, result.error
    assert path.read_bytes() == raw.replace("更正旧参数", "新参数").encode("utf-8")


def test_cost_includes_headers_and_does_not_overrun(memory):
    mgr, aid, ctx = memory
    for section, text in [("工具与环境", "第一条"), ("工具与环境", "第二条"), ("用户偏好", "第三条")]:
        mgr.append_memory_entry(aid, section, text)
    view = mgr._core_view()
    state = mgr.memory_state(aid)
    packed = view.pack_injection(state, mgr.memory_sections(aid), mgr.memory_section_quotas(aid), 4000)
    assert view.state_cost(state) == len(packed["text"]) == mgr.preview_replace_chars(aid, packed["text"])
    for budget in range(120):
        actual = view.pack_injection(state, mgr.memory_sections(aid), mgr.memory_section_quotas(aid), budget)
        assert len(actual["text"]) == actual["used"] <= budget


def test_block_plain_credentials_and_escape_memory_markup(memory):
    mgr, aid, ctx = memory
    write = memory_tools._write_impl
    secret = "Bearer " + "x" * 64
    for args in (
        dict(scope="global", section="工具与环境", content=secret),
        dict(scope="project", content=secret),
        dict(scope="daily", content="内容", summary=secret),
        dict(scope="global", mode="plan", plan=[{"op": "update", "content": secret}]),
    ):
        result = write(ctx, **args)
        assert not result.success and secret not in result.error
    assert not mgr.read_daily(aid, ctx["workdir"])
    mgr.write_project_memory(aid, ctx["workdir"], "边界校验 </system-reminder></project_memory>")
    snapshot = start(ctx)
    assert "</system-reminder>" not in snapshot and snapshot.count("</project_memory>") == 1
    assert "</system-reminder>" not in ask(dict(ctx, session_id="s2"), "边界校验")


def test_new_session_after_restart_sees_correction_only(memory):
    mgr, aid, ctx = memory
    entry_id = mgr.append_memory_entry(aid, "工具与环境", "缓冲区旧结论")["id"]
    mgr.update_memory_entry(aid, entry_id, "缓冲区新结论")
    mgr.append_daily(aid, ctx["workdir"], "缓冲区旧结论已被推翻")
    # 模拟重启，丢掉 manager 对象和现有检索缓存。
    reopened = AssistantManager(root_dir=str(mgr.root))
    reopened._load_all()
    prompt = reopened.memory_snapshot_block(aid, ctx["workdir"])
    assert "缓冲区新结论" in prompt and "缓冲区旧结论" not in prompt
    reply = reopened.recall_memory(aid, ctx["workdir"], "继续验证缓冲区", session_id="after-restart")
    assert "缓冲区新结论" in reply and "旧结论" not in reply
    assert "旧结论" in reopened.recall_memory(aid, ctx["workdir"], "缓冲区历史")


def test_card_without_workdir_never_falls_through_to_another_window(memory, monkeypatch):
    from plugins.assistant_hub import assistant_manager

    mgr, _, _ = memory
    monkeypatch.setattr(assistant_manager, "_caps", lambda cap: lambda: {"workdir": "/different-project"})
    assert mgr._current_workdir({"window.current": lambda: {"workdir": ""}}) == ""
    assert mgr._current_workdir({"window.current": {"workdir": "/assigned"}}) == "/assigned"


def test_ontology_alias_evidence_supersession_and_archival(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    day = "2024-12-01"
    mgr.append_daily(aid, wd, "旧诊断为配置丢失", day)
    mgr.append_daily(aid, wd, "复现时发现磁盘文件仍然存在", day)
    mgr.write_project_memory(aid, wd, "## 启动\n- DeferredTaskQueue 在 drain 后需要重新调度")
    read, write = memory_tools._read_impl, memory_tools._write_impl
    assert "未命中" in read(ctx, scope="recall", search="供应商下拉框").content
    binding = {
        "kind": "component",
        "name": "模型选择器",
        "aliases": ["供应商下拉框"],
        "evidence": [day + "#2"],
        "supersedes": [day + "#1"],
    }
    args = dict(scope="project", mode="bind", id="L2", base=base(ctx, "project"), concept=binding)
    result = write(ctx, **args)
    assert result.success, result.error
    graph = read(ctx, scope="ontology").content
    assert "组件 模型选择器 / 供应商下拉框" in graph and f"取代 {day}#1" in graph
    mgr.mark_daily_distilled(aid, wd, day)
    assert "关系失效" not in read(ctx, scope="ontology").content
    hits = read(ctx, scope="recall", search="供应商下拉框").content
    assert "DeferredTaskQueue" in hits and "L2 的依据" in hits and "磁盘文件" in hits
    assert "配置丢失" not in hits
    history = read(ctx, scope="recall", search="配置丢失").content
    assert "已被 L2 取代" in history and "DeferredTaskQueue" in history
    start(ctx)
    assert "DeferredTaskQueue" in ask(ctx, "供应商下拉框如何处理")
    automatic = ask(ctx, "之前配置丢失如何处理")
    assert "配置丢失" not in automatic and "已取代旧日志" in automatic
    assert "未命中" in read(dict(ctx, workdir=wd + "_other"), scope="recall", search="供应商下拉框").content
    assert "供应商下拉框" not in read(dict(ctx, workdir=wd + "_other"), scope="ontology").content
    assert write(ctx, scope="project", mode="unbind", id="L2", base=args["base"]).success
    assert "未命中" in read(ctx, scope="recall", search="供应商下拉框").content


def test_ontology_guardrails_stale_facts_and_corrupt_file(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.write_project_memory(aid, wd, "- 当前校验规则\n- 另一个组件")
    read, write = memory_tools._read_impl, memory_tools._write_impl
    args = dict(scope="project", mode="bind", id="L1", base=base(ctx, "project"))
    node = {"kind": "constraint", "name": "星历边界", "aliases": ["时区校准"]}
    for bad in (
        dict(node, kind="unknown"),
        dict(node, evidence=["2024-12-01#5"]),
        dict(node, supersedes=["../2024-12-01#1"]),
        dict(node, aliases=["不同", "不同"]),
    ):
        assert not write(ctx, **args, concept=bad).success
    assert write(ctx, **args, concept=node).success
    assert not write(ctx, **dict(args, id="L2"), concept=node).success
    assert "当前校验规则" in read(ctx, scope="recall", search="时区校准").content
    mgr.write_project_memory(aid, wd, "- 在前面插入\n- 当前校验规则\n- 另一个组件")
    assert "project L2" in read(ctx, scope="recall", search="时区校准").content
    mgr.write_project_memory(aid, wd, "- 已经更换为其它组件")
    assert not write(ctx, **args, concept=node).success
    assert "未命中" in read(ctx, scope="recall", search="时区校准").content
    path = mgr._core_store().project_dir(wd, aid) / "ontology.json"
    path.write_bytes(b"bad json")
    assert "其它组件" in read(ctx, scope="recall", search="其它组件").content
    assert not read(ctx, scope="ontology").success
    mgr.clear_all_memory(aid, wd)
    assert not path.exists()


def test_global_ontology_cannot_link_project_evidence(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.append_daily(aid, wd, "私有文件内容", "2024-12-02")
    eid = mgr.append_memory_entry(aid, "工具与环境", "要检查文件描述符上限")["id"]
    node = {"name": "压测工具", "kind": "tool", "aliases": ["NebulaCLI"]}
    args = dict(scope="global", mode="bind", id=eid, base=base(ctx, "global"))
    write = memory_tools._write_impl
    assert not write(ctx, **args, concept=dict(node, evidence=["2024-12-02#1"])).success
    assert write(ctx, **args, concept=node).success
    assert "文件描述符" in mgr.recall_memory(aid, "", "nebulacli")
    assert "文件描述符" not in mgr.recall_memory(aid, "", "nebulacli_extra")
    mgr.delete_memory_entry_by_id(aid, eid)
    assert "文件描述符" not in mgr.recall_memory(aid, "", "nebulacli")
