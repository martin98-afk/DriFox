"""真实助手、工具和磁盘间的跨轮记忆契约，全程使用临时数据目录。"""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path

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
    workdir = tmp_path / "project"
    workdir.mkdir()
    ctx = {"session_id": "s1", "workdir": str(workdir)}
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


def test_dry_run_id_confirms_only_the_previewed_replacement(memory):
    mgr, aid, ctx = memory
    mgr.append_memory_entry(aid, "工具与环境", "原始条目")
    write = memory_tools._write_impl
    preview = write(ctx, scope="global", dry_run=True, content="## 工具与环境\n- 新条目")
    assert preview.success, preview.error
    draft_id = preview.data["id"]
    assert draft_id in preview.content and "删除 1 条" in preview.content
    assert "原始条目" in mgr.read_global_memory(aid)
    assert not mgr.memory_snapshots(aid, "global")
    assert not write(dict(ctx, session_id="s2"), id=draft_id).success
    assert not write(ctx, id=draft_id, content="偷换正文").success
    result = write(ctx, id=draft_id)
    assert result.success, result.error
    assert "新条目" in mgr.read_global_memory(aid)
    assert "原始条目" not in mgr.read_global_memory(aid)
    assert not write(ctx, id=draft_id).success


def test_dry_run_id_rejects_stale_base_and_expiry(memory, monkeypatch):
    mgr, aid, ctx = memory
    write = memory_tools._write_impl
    args = dict(scope="global", dry_run=True, content="## 工具与环境\n- 预览条目")
    mgr.append_memory_entry(aid, "工具与环境", "原始条目")
    old_base = base(ctx, "global")
    draft_id = write(ctx, **args, base=old_base).data["id"]
    mgr.append_memory_entry(aid, "工具与环境", "并发写入")
    assert not write(ctx, **args, base=old_base).success
    stale = write(ctx, id=draft_id)
    assert not stale.success and "版本冲突" in stale.error
    expired_id = write(ctx, **args).data["id"]
    now = memory_tools.time.monotonic()
    monkeypatch.setattr(memory_tools.time, "monotonic", lambda: now + 601)
    expired = write(ctx, id=expired_id)
    assert not expired.success and "过期" in expired.error
    assert not (Path(ctx["workdir"]) / ".drifox-memory-drafts" / f"{expired_id}.md").exists()
    assert "并发写入" in mgr.read_global_memory(aid)
    assert "预览条目" not in mgr.read_global_memory(aid)


def test_invalid_draft_can_be_edited_and_revalidated_without_resending(memory):
    mgr, aid, ctx = memory
    write = memory_tools._write_impl
    failed = write(ctx, scope="global", dry_run=True, content="## 错误分区\n- 保留正文")
    assert not failed.success and "第 1 行" in failed.error and "错误分区" in failed.error
    draft_id = failed.data["id"]
    path = Path(failed.data["path"])
    assert path.is_relative_to(Path(ctx["workdir"])) and path.is_file()
    assert not write(ctx, id=draft_id).success
    assert write(ctx, id=draft_id, dry_run=True).data == failed.data
    edit = import_module("plugins.system-core.tools.file_tools")._edit_impl
    result = edit(ctx, path=str(path), oldString="## 错误分区", newString="## 工具与环境")
    assert result.success, result.error
    preview = write(ctx, id=draft_id, dry_run=True)
    assert preview.success and preview.data == failed.data
    path.write_text("## 工具与环境\n- 再改一行", encoding="utf-8")
    assert not write(ctx, id=draft_id).success
    assert "再改一行" not in mgr.read_global_memory(aid)
    assert not write(ctx, id=draft_id).success
    assert write(ctx, id=draft_id, dry_run=True).success
    assert write(ctx, id=draft_id).success
    assert "再改一行" in mgr.read_global_memory(aid)
    assert not path.exists()


def test_draft_does_not_save_initial_credentials(memory):
    _, _, ctx = memory
    result = memory_tools._write_impl(
        ctx, scope="global", dry_run=True, content="## 工具与环境\n- password=exampleSecret12345"
    )
    assert not result.success and not result.data
    assert not list(Path(ctx["workdir"]).rglob("*.md"))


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

    from plugins.conversation_engine.core.conversation.backend import _inject_hook_to_session
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from plugins.conversation_engine.core.hooks.hook_manager import Hook, HookWorker
    from plugins.tool_runtime.loaders.plugin_tool_loader import _run_register
    from plugins.tool_runtime.toolkit.registry import ToolRegistry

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
    stop_groups = json.loads(hooks_file.read_text(encoding="utf-8"))["hooks"]["Stop"]
    stop_hook = next(h for group in stop_groups for h in group["hooks"] if h["function"].endswith(":on_stop"))
    worker.hook = Hook(type="python", function=stop_hook["function"], config_file=str(hooks_file))
    worker.event_name = "Stop"
    worker.context = dict(context, reason="completed", last_assistant_message="采用了绝对路径")
    assert worker._execute_python() == ("", True)
    assert "召回 1" in read.impl(ctx, scope="quality").content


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
    assert "供应商下拉框 是 模型选择器 的别名" in hits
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


def _bind(memory, line, name, **options):
    mgr, aid, ctx = memory
    return mgr.bind_memory_concept(
        aid, ctx["workdir"], "project", f"L{line}", base(ctx, "project"), dict(kind="decision", name=name, **options)
    )


def stop(ctx, answer, reason="completed"):
    inject_assistant.on_stop("Stop", dict(pre_context(ctx, ""), last_assistant_message=answer, reason=reason))


def test_feedback_observed_vs_verified_rejection_and_session_boundaries(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.write_project_memory(aid, wd, "银杏专线=R-6539")
    _bind(memory, 1, "银杏专线", subject="路由", value="R-6539")
    args = dict(scope="project", mode="feedback", id="L1", outcome="used")
    assert not memory_tools._write_impl(ctx, **args).success
    start(ctx)
    ask(ctx, "怎样分派到银杏专线？不持久化这段话")
    for wrong in (dict(ctx, workdir=wd + "2"), dict(ctx, session_id="s2")):
        assert not memory_tools._write_impl(wrong, **args).success
    assert not memory_tools._write_impl(ctx, **dict(args, outcome="verified")).success
    stop(ctx, "JOB1@R-6539")
    stop(ctx, "重复 Stop 不得重记")
    info = mgr.memory_inspection(aid, wd)
    assert len(info["events"]) == 1
    event = info["events"][0]
    assert event["status"] == "observed" and "已验证 0" in info["quality"]
    mgr.review_memory_use(aid, wd, event["id"], "verified")
    assert "有效复用 1/1" in mgr.memory_quality(aid, wd)
    assert not mgr.memory_inspection(aid, wd + "2")["events"]
    on_disk = mgr._core_feedback()._path(mgr, aid, wd).read_text(encoding="utf-8")
    assert all(raw not in on_disk for raw in ("不持久化", "JOB1", "R-6539", ctx["session_id"]))
    assert not memory_tools._write_impl(ctx, **args).success
    ask(ctx, "银杏专线还是 R-6539 吗")
    stop(ctx, "R-6539")
    assert mgr.memory_inspection(aid, wd)["events"][0]["status"] == "recalled"
    ask(ctx, "银杏专线")
    assert memory_tools._write_impl(ctx, **args).success
    stop(ctx, "部分回答", reason="error")
    assert len(mgr.memory_inspection(aid, wd)["events"]) == 2


def test_manual_feedback_dedup_rank_and_clear(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.write_project_memory(aid, wd, "星盘测试使用 A 方案\n星盘测试使用 B 方案")
    for _ in range(2):
        assert memory_tools._read_impl(ctx, scope="recall", search="星盘测试").success
    for ref, kind in [("L1", "irrelevant"), ("L2", "used")]:
        result = memory_tools._write_impl(ctx, scope="project", mode="feedback", id=ref, outcome=kind)
        assert result.success, result.error
    stop(ctx, "已完成")
    info = mgr.memory_inspection(aid, wd)
    assert len(info["events"]) == 2 and "已标误召回 1/2" in info["quality"]
    event = next(e for e in info["events"] if e["ref"] == "L2")
    mgr.review_memory_use(aid, wd, event["id"], "verified", source="test")
    assert mgr.search_memory_records(aid, wd, "星盘测试")[0].ref == "L2"
    assert "已验证 1" in memory_tools._read_impl(ctx, scope="quality").content
    ask(ctx, "星盘测试")
    mgr.clear_all_memory(aid, wd)
    stop(ctx, "完成")
    assert not mgr.memory_inspection(aid, wd)["events"]


@pytest.mark.parametrize("mode", ["correct", "patch", "update"])
def test_correct_preserves_aliases_invalidates_evidence_and_resets_weight(memory, mode):
    mgr, aid, ctx = memory
    scope = "global" if mode == "update" else "project"
    wd = ctx["workdir"]
    old = "银杏专线=R-2345"
    new = "银杏专线=R-5789"
    if scope == "global":
        ref = mgr.append_memory_entry(aid, "工具与环境", old)["id"]
        links = {}
    else:
        mgr.write_project_memory(aid, wd, "- " + old)
        mgr.append_daily(aid, wd, "原始诊断", "2023-01-02")
        mgr.append_daily(aid, wd, "曾经成立", "2023-01-02")
        ref = "L1"
        links = dict(evidence=["2023-01-02#2"], supersedes=["2023-01-02#1"])
    mgr.bind_memory_concept(
        aid,
        wd,
        scope,
        ref,
        base(ctx, scope),
        dict(name="银杏专线", kind="decision", aliases=["北山通道"], subject="路由", value="R-2345", **links),
    )
    assert old in start(ctx)
    assert old in ask(ctx, "北山通道")
    stop(ctx, "R-2345")
    event = mgr.memory_inspection(aid, wd)["events"][0]
    mgr.review_memory_use(aid, wd, event["id"], "verified")
    args = dict(scope=scope, mode=mode, id=ref, content=new, base=base(ctx, scope))
    if mode == "patch":
        args.update(before="R-2345", content="R-5789")
    result = memory_tools._write_impl(ctx, **args)
    assert result.success, result.error
    assert not memory_tools._write_impl(ctx, **dict(args, content="银杏专线=R-3333")).success
    assert new in ask(ctx, "北山通道")
    info = mgr.memory_inspection(aid, wd)
    corrected = info["events"][0]
    assert corrected["status"] == "rejected" and corrected["key"] == event["key"]
    assert corrected["replacement"] not in mgr._core_feedback().weights(mgr, aid, wd)
    node = next(iter(info["nodes"].values()))
    assert not node["evidence"] and node["value"] == "R-5789"
    if scope == "project":
        assert "2023-01-02#1" in node["supersedes"]
    fresh = dict(ctx, session_id="fresh")
    snapshot = start(fresh)
    assert new in snapshot and old not in snapshot
    assert new in ask(fresh, "北山通道")


def test_temporal_version_and_conflict_apply_to_all_injections(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.write_project_memory(aid, wd, "源端口=1111\n源端口=2222\n源端口=3333\n源端口=4444\n源端口=5555")
    _bind(memory, 1, "旧端口", valid_until="2001-01-01")
    _bind(memory, 2, "待迁移", valid_from="2999-01-01")
    _bind(memory, 3, "指定端口", version="v2.1")
    snapshot = start(ctx)
    assert "冲突" in snapshot and all(str(i) * 4 not in snapshot for i in range(1, 6))
    result = ask(ctx, "源端口现在是多少")
    assert "冲突" in result and "4444" not in result and "5555" not in result
    assert "3333" in ask(ctx, "源端口 v2.1 当前是多少")
    result = memory_tools._read_impl(ctx, scope="recall", search="源端口", version="v2.1").content
    assert "3333" in result and "4444" not in result and "1111" not in result
    assert "已过期" in mgr.recall_memory(aid, wd, "历史源端口")
    assert "冲突 2 条" in mgr.memory_quality(aid, wd)
    raw = memory_tools._read_impl(ctx, scope="project").content
    assert "L1 已过期" in raw and "L2 尚未生效" in raw and "L4 冲突" in raw
    assert "2222" not in mgr.recall_memory(aid, wd, "源端口")
    for opts in (
        dict(valid_from="bad"),
        dict(valid_until="2025-02-29"),
        dict(valid_from="2024-01-01", valid_until="2023-01-01"),
        dict(subject="源端口"),
        dict(value="not found", subject="源端口"),
        dict(fix="不存在的实体"),
    ):
        with pytest.raises(ValueError):
            _bind(memory, 1, "错误节点", **opts)


def test_scoped_conflicts_override_and_reopen(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.append_memory_entry(aid, "工具与环境", "缓存策略=ALPHA")
    mgr.write_project_memory(aid, wd, "缓存策略=BETA")
    assert "ALPHA" not in start(ctx)
    assert "ALPHA" not in mgr.recall_memory(aid, wd, "缓存策略")
    assert "ALPHA" in start(dict(ctx, workdir=""))
    _bind(memory, 1, "特殊缓存", valid_until="2020-01-01")
    assert "BETA" not in start(ctx) and "ALPHA" in start(ctx)


def test_causal_three_hops_rename_cycle_and_stale_graph(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.write_project_memory(aid, wd, "窗口出现异常\n队列为空\n增加调度\n重开窗口核对")
    _bind(memory, 4, "复测动作")
    _bind(memory, 3, "处理方法", verify="复测动作")
    _bind(memory, 2, "故障原因", fix="处理方法")
    _bind(memory, 1, "入口故障", cause="故障原因")
    _bind(memory, 4, "复测动作", cause="入口故障")
    result = mgr.recall_memory(aid, wd, "入口故障")
    assert result.count("窗口出现异常") == 1
    assert "原因 → 修复 → 验证" in result and "重开窗口核对" in result
    old = mgr.memory_inspection(aid, wd)
    _bind(memory, 2, "真实原因", fix="处理方法")
    with pytest.raises(ValueError, match="本体已更新"):
        mgr.bind_memory_concept(
            aid, wd, "project", "L1", base(ctx, "project"), None, expected=old["revisions"]["project"]
        )
    assert "重开窗口核对" in mgr.recall_memory(aid, wd, "入口故障")
    mgr.bind_memory_concept(aid, wd, "project", "L2", base(ctx, "project"), None)
    assert "重开窗口核对" not in mgr.recall_memory(aid, wd, "入口故障")


def test_log_feedback_and_corrupted_index_fallback(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.append_daily(aid, wd, "银杏演练=R-2111", "2024-05-01")
    assert "R-2111" in ask(ctx, "银杏演练")
    args = dict(scope="daily", id="2024-05-01#1", mode="feedback", outcome="failed")
    assert memory_tools._write_impl(ctx, **args).success
    stop(ctx, "执行失败")
    assert "失败 1" in mgr.memory_quality(aid, wd)
    path = mgr._core_feedback()._path(mgr, aid, wd)
    path.write_bytes(b"bad")
    assert "R-2111" in ask(dict(ctx, session_id="s3"), "银杏演练")
    stop(dict(ctx, session_id="s3"), "完成")
    assert path.read_bytes() == b"bad"
    assert not memory_tools._read_impl(ctx, scope="quality").success


def test_dense_degrades_without_local_encoder(memory, monkeypatch):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.write_project_memory(aid, wd, "账号登录失败\n显示器黑屏\n车辆无法启动")
    semantic = mgr._core_semantic()
    monkeypatch.delenv("DRIFOX_MEMORY_ENCODER", raising=False)
    assert not mgr.recall_memory(aid, wd, "帐户登不进去")
    monkeypatch.setenv("DRIFOX_MEMORY_ENCODER", wd + "/absent")
    assert "显示器" in mgr.recall_memory(aid, wd, "显示器黑屏")
    assert not semantic.scores("missing", [], False)


def test_local_dense_optional_live_encoder(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    if not mgr._core_semantic().configured():
        pytest.skip("设 DRIFOX_MEMORY_ENCODER 指向 BGE small zh v1.5 的 ONNX 目录后测试真实句向量")
    mgr.write_project_memory(aid, wd, "账号登录失败\n显示器黑屏\n车辆无法启动")
    for query, answer in (
        ("帐户登不进去", "账号登录失败"),
        ("屏幕一片漆黑", "显示器黑屏"),
        ("汽车打不着火", "车辆无法启动"),
    ):
        assert answer in mgr.recall_memory(aid, wd, query)
    assert "账号登录失败" in ask(ctx, "帐户登不进去")
    assert not mgr.recall_memory(aid, wd, "汇率查询")
    mgr.write_project_memory(aid, wd, "账号已注销")
    assert "账号登录失败" not in mgr.recall_memory(aid, wd, "帐户登不进去")


def test_last_read_is_single_turn_session_and_project_scoped(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.write_project_memory(aid, wd, "- 环境代号=violet")
    args = dict(scope="project", mode="correct", id="L1", base="last_read", content="- 环境代号=gold")
    write = memory_tools._write_impl
    assert not write(ctx, **args).success
    base(ctx, "project")
    assert not write(dict(ctx, session_id="s2"), **args).success
    assert not write(dict(ctx, workdir=wd + "2"), **args).success
    ask(ctx, "开启新轮次")
    assert not write(ctx, **args).success
    base(ctx, "project")
    mgr.write_project_memory(aid, wd, "- 环境代号=green")
    assert not write(ctx, **args).success
    assert "green" in mgr.read_project_memory(aid, wd)
    base(ctx, "project")
    assert write(ctx, **args).success
    assert mgr.read_project_memory(aid, wd).strip() == "- 环境代号=gold"


def test_rejection_does_not_change_bound_identity_on_failed_write(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.write_project_memory(aid, wd, "路由代号=R123")
    _bind(memory, 1, "路由代号", aliases=["分配路径"], subject="路由", value="R123")
    mgr.get(aid).project_memory_max_chars = 30
    result = memory_tools._write_impl(
        ctx, scope="project", mode="correct", base=base(ctx, "project"), id="L1", content="路由代号=" + "Z" * 70
    )
    assert not result.success
    assert "R123" in mgr.recall_memory(aid, wd, "分配路径")
    assert not mgr.memory_inspection(aid, wd)["events"]


def test_bound_append_requires_real_evidence_and_respects_budget(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.append_daily(aid, wd, "银杏策略=old", "2024-01-02", summary="昨日判断")
    concept = dict(name="银杏策略", kind="decision", supersedes=["2024-01-02#1"])
    args = dict(scope="project", mode="append", section="策略", content="银杏策略=new", concept=concept)
    write = memory_tools._write_impl
    assert not write(ctx, **dict(args, concept=dict(concept, supersedes=["2024-01-02#2"]))).success
    assert not mgr.read_project_memory(aid, wd)
    mgr.get(aid).project_memory_max_chars = 32
    assert not write(ctx, **dict(args, content="银杏策略=" + "X" * 60)).success
    assert not mgr.read_project_memory(aid, wd)
    assert not mgr._core_ontology()._path(mgr, aid, wd, "project").exists()
    concept.update(aliases=["银杏策略"], supersedes=["daily 2024-01-02 #1"])
    assert write(ctx, **args).success
    assert "取代 2024-01-02#1" in mgr.memory_ontology(aid, wd)
    current = ask(ctx, "之前银杏策略")
    assert "=new" in current and "=old" not in current
    assert "=old" in mgr.read_daily(aid, wd, "2024-01-02")


def test_read_by_id_correction_with_list_marker(memory):
    mgr, aid, ctx = memory
    ref = mgr.append_memory_entry(aid, "工具与环境", "全局工具=ABCD")["id"]
    read = memory_tools._read_impl(ctx, scope="global", id=ref)
    assert "base: " in read.content
    result = memory_tools._write_impl(
        ctx, scope="global", mode="correct", base="last_read", id=ref, content=f"- [{ref}] 全局工具=DEFG"
    )
    assert result.success, result.error
    assert mgr.memory_state(aid)["entries"][ref]["active"]["text"] == "全局工具=DEFG"


def test_expired_decision_cannot_silently_fall_back_to_old_log(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    mgr.append_daily(aid, wd, "自动下发策略=old")
    mgr.write_project_memory(aid, wd, "自动下发策略=stale")
    _bind(memory, 1, "自动下发策略", valid_until="2020-01-01")
    start(ctx)
    assert not ask(ctx, "自动下发策略是什么")
    assert "old" in ask(ctx, "历史自动下发策略")


def test_feedback_is_bounded_and_stale_scope_is_ignored(memory):
    mgr, aid, ctx = memory
    wd = ctx["workdir"]
    feedback = mgr._core_feedback()
    mgr.write_project_memory(aid, wd, "文件编码=UTF-8")
    ask(ctx, "文件编码")
    mgr.get(aid).memory_enabled = False
    stop(ctx, "UTF-8")
    assert not feedback.history(mgr, aid, wd)
    mgr.get(aid).memory_enabled = True
    ask(ctx, "文件编码")
    stop(ctx, "UTF-8")
    item = feedback.history(mgr, aid, wd)[0]
    feedback._commit(mgr, aid, wd, [dict(item, id=str(n)) for n in range(600)])
    saved = feedback.history(mgr, aid, wd)
    assert len(saved) == 512 and saved[0]["id"] == "88"
    assert mgr._core_recall().log_by_ref(mgr._core_store(), wd, aid, "bad#1") is None


def test_model_replay_fails_closed_before_request_on_hot_reload(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from tools import verify_assistant_memory as live

    monkeypatch.delitem(sys.modules, "assistant_hub_manager", raising=False)
    monkeypatch.setattr(live.httpx, "post", lambda *a, **kw: pytest.fail("不得发送网络请求"))
    with live.isolated_root() as root:
        runner = live.Replay(root, "offline")
        assert runner.mgr._default_root() == root / "data" / "assistant_hub"
        with monkeypatch.context() as change:
            change.setattr(runner.hooks, "on_session_start", lambda *a: "非本轮快照")
            with pytest.raises(RuntimeError, match="快照与合成数据不一致"):
                runner.turn("blind", "测试")
        with monkeypatch.context() as change:
            change.setenv("DRIFOX_DATA_DIR", str(tmp_path))
            with pytest.raises(RuntimeError, match="数据目录未隔离"):
                runner.turn("blind", "测试")
        with monkeypatch.context() as change:
            change.setitem(sys.modules, "assistant_hub_manager", SimpleNamespace())
            with pytest.raises(RuntimeError, match="热重载"):
                runner.complete("test", [], [])
        runner.module_stamp -= 1
        with pytest.raises(RuntimeError, match="热重载"):
            runner.turn("blind", "测试")
        assert runner.requests == 0


def test_replay_real_registry_offline_roundtrip_and_module_switch(monkeypatch):
    """不访问网络，模拟提供商的工具调用格式。核对回放使用的钩子和工具确实共享临时目录。"""
    import sys
    from types import SimpleNamespace
    from tools import verify_assistant_memory as live

    monkeypatch.delitem(sys.modules, "assistant_hub_manager", raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-only")
    replies = iter(
        [
            [{"type": "tool_use", "id": "a", "name": "memory_read", "input": {"scope": "project"}}],
            [
                {
                    "type": "tool_use",
                    "id": "b",
                    "name": "memory_write",
                    "input": {
                        "scope": "project",
                        "mode": "correct",
                        "base": "last_read",
                        "id": "L1",
                        "content": "银杏通道=R-2111",
                    },
                }
            ],
            [{"type": "text", "text": "已更正"}],
            [{"type": "text", "text": "JOB-31@R-2111"}],
        ]
    )
    sent = []

    def offline(url, *, json, **kwargs):
        assert url.startswith("https://example.invalid/")
        sent.append(str(json))
        return SimpleNamespace(
            is_success=True, status_code=200, json=lambda: dict(model="offline", content=next(replies))
        )

    monkeypatch.setattr(live.httpx, "post", offline)
    with live.isolated_root() as root:
        runner = live.Replay(root, "offline")
        runner.mgr.write_project_memory(runner.aid, runner.wd, "银杏通道=R-9999")
        runner.turn("correction", "更正银杏通道为 R-2111", correcting=True)
        runner.reload()
        runner.verify("job", "新工单 JOB-31 使用银杏通道", "JOB-31@R-2111", "project", forbidden="R-9999", bare=True)
        assert len(sent) == 4 and "R-9999" not in sent[-1] and "R-2111" in sent[-1]
        assert "已验证 1" in runner.mgr.memory_quality(runner.aid, runner.wd)
        with monkeypatch.context() as change:
            change.setattr(runner.module.AssistantManager, "_instance", None)
            with pytest.raises(RuntimeError, match="助手已被切换"):
                runner.complete("never", [], [])
        assert len(sent) == 4


def test_manager_hot_reload_preserves_explicit_root(tmp_path, monkeypatch):
    import sys

    monkeypatch.delitem(sys.modules, "assistant_hub_manager", raising=False)
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path / "default"))
    first = inject_assistant._ensure_manager_module()
    root = tmp_path / "isolated"
    mgr = first.AssistantManager.get_instance(root_dir=str(root))
    mgr.append_memory_entry(mgr.active_id(), "工具与环境", "仅见隔离目录")
    first._source_mtime = -1
    refreshed = inject_assistant._ensure_manager_module()
    assert refreshed is not first
    fresh = refreshed.AssistantManager.get_instance()
    assert fresh.root == root
    assert "仅见隔离目录" in fresh.memory_snapshot_block(fresh.active_id())
    assert not (tmp_path / "default" / "assistant_hub").exists()
