# -*- coding: utf-8 -*-
"""show_artifacts 工具回归（plugins/artifacts-manager/tools/show_artifacts.py）"""

import sys
from importlib import import_module
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_mod = import_module("plugins.artifacts-manager.tools.show_artifacts")


def _ctx(tmp_path):
    return {"workdir": str(tmp_path)}


def test_schema_contract():
    fn = _mod._SCHEMA["function"]
    assert fn["name"] == "show_artifacts"
    assert fn["parameters"]["required"] == ["items"]
    item_schema = fn["parameters"]["properties"]["items"]["items"]
    assert item_schema["type"] == "object"
    assert item_schema["required"] == ["path", "description"]


def test_items_carry_description(tmp_path):
    a = tmp_path / "a.png"
    a.write_bytes(b"x" * 3)
    b = tmp_path / "b.md"
    b.write_text("hi", encoding="utf-8")
    r = _mod._show_impl(
        _ctx(tmp_path),
        items=[
            {"path": "a.png", "description": "近 12 个月销售趋势图"},
            {"path": str(b), "description": "完整分析报告"},
        ],
    )
    assert r.success
    assert [i["description"] for i in r.artifacts] == ["近 12 个月销售趋势图", "完整分析报告"]
    assert "近 12 个月销售趋势图" in r.content


def test_multiple_paths_mounted(tmp_path):
    a = tmp_path / "a.png"
    a.write_bytes(b"x" * 3)
    b = tmp_path / "b.md"
    b.write_text("hi", encoding="utf-8")
    r = _mod._show_impl(_ctx(tmp_path), paths=["a.png", str(b)])
    assert r.success
    assert [i["path"] for i in r.artifacts] == [str(a), str(b)]
    assert r.artifacts[0]["size"] == 3


def test_compact_preview_uses_captions_and_names():
    args = {"items": [{"path": "/tmp/a.png", "description": "原图"}, {"path": "/tmp/b.mp4"}, {"path": "/tmp/c.svg"}]}
    assert _mod._preview(args) == "原图 · b.mp4 等 3 项"
    assert _mod._preview({"paths": ["sub/file.txt"]}) == "file.txt"


def test_relative_resolves_against_workdir(tmp_path):
    f = tmp_path / "sub" / "r.txt"
    f.parent.mkdir()
    f.write_text("x", encoding="utf-8")
    r = _mod._show_impl(_ctx(tmp_path), paths=["sub/r.txt"])
    assert r.artifacts[0]["path"] == str(f)


def test_missing_path_skipped(tmp_path):
    ok = tmp_path / "ok.txt"
    ok.write_text("x", encoding="utf-8")
    r = _mod._show_impl(_ctx(tmp_path), paths=["ok.txt", "nope.txt"])
    assert r.success
    assert [i["path"] for i in r.artifacts] == [str(ok)]
    assert "nope.txt" in r.content


def test_all_missing_fails(tmp_path):
    r = _mod._show_impl(_ctx(tmp_path), paths=["a.txt", "b.txt"])
    assert not r.success
    assert "没有可展示的文件" in r.error


def test_directory_skipped(tmp_path):
    (tmp_path / "dir").mkdir()
    r = _mod._show_impl(_ctx(tmp_path), paths=["dir"])
    assert not r.success


def test_cap_at_eight(tmp_path):
    names = []
    for i in range(10):
        (tmp_path / f"f{i}.txt").write_text("x", encoding="utf-8")
        names.append(f"f{i}.txt")
    r = _mod._show_impl(_ctx(tmp_path), paths=names)
    assert len(r.artifacts) == 8
    assert "上限" in r.content


def test_empty_paths_fails(tmp_path):
    r = _mod._show_impl(_ctx(tmp_path), paths=[])
    assert not r.success


def test_primary_visual_delivery_guide(monkeypatch):
    import json

    from plugins.hook_dispatch.core.hooks.hook_manager import HookManager
    from plugins.foundation.utils.config import Settings

    root = _REPO_ROOT / "plugins/artifacts-manager"
    manifest = json.loads((root / ".drifox-plugin/plugin.json").read_text(encoding="utf-8"))
    assert manifest["components"]["hooks"]
    for field in ("hooks", "skill_to_hooks", "hook_states", "hook_overrides", "config_watchers", "restore_snapshots"):
        monkeypatch.setattr(HookManager, "_shared_" + field, {})
    manager = HookManager(thread_pool=object())
    manager.load_hooks_from_directory_flat(root / "hooks", skill_name=manifest["name"], is_system_plugin=True)

    def prompt(role):
        results = manager.trigger_event("BuildSystemPrompt", context={"current_role": role}, trigger_async=False)
        return "".join(r.output for r in results if r.success and r.add_to_context)

    preference = Settings.get_instance().llm_visual_preference
    monkeypatch.setattr(preference, "value", True)
    guide = prompt("primary")
    assert all(word in guide for word in ("主动", "进展", "最终", "真实截图", "敏感", "纯文字", "JSON"))
    assert "绝对路径" in guide and "![" in guide and ".mp4" in guide and "show_artifacts" in guide
    assert not prompt("subagent")

    def delivered(session, tool="Read", native="read", content="验收通过，成品已保存到 out/board.webp", file=""):
        context = {
            "current_role": "primary",
            "session_id": session,
            "tool_name": tool,
            "tool_name_native": native,
            "file": file,
            "tool_result": {"success": True, "content": content},
        }
        results = manager.trigger_event("PostToolUse", context=context, current_message="汇报进度", trigger_async=False)
        return "".join(r.output for r in results if r.success and r.add_to_context)

    hint = delivered("first")
    assert "绝对路径" in hint and "board.webp" not in hint
    assert not delivered("first")
    assert delivered("second") == hint
    # ToolResources 传给 matcher 的是注册表首个别名，钩子上下文还保留原生名。
    for alias in ("present_files", "show_files", "Show_artifacts"):
        assert not delivered(alias, alias, "show_artifacts", "已放入成果栏：index.html")
        assert delivered(alias, alias, "show_artifacts", "已放入成果栏：![预览](/demo.png)") == hint
        assert not delivered(alias)
    manager.trigger_event("PreUserMessage", context={"session_id": "first"}, trigger_async=False)
    assert delivered("first") == hint
    preference.value = False
    quiet = prompt("primary")
    assert "优先使用简洁文字" in quiet and "照常完成并展示" in quiet and "capture_preview" not in quiet
    assert not prompt("subagent")
    assert not delivered("quiet")
    assert not delivered("quiet", "Write", "write", "ok", "index.html")
    assert not delivered("quiet", "Capture_preview", "capture_preview", "![预览](/demo.png)")
    preference.value = True
    assert prompt("primary") == guide
    assert "capture_preview" not in guide
    assert not delivered("quiet", "Write", "write", "ok", "index.html")
    assert delivered("market", "Capture_preview", "capture_preview", "已生成并登记页面预览\n![页面](/demo.png)") == hint
    assert delivered("quiet") == hint
    manager.unregister_skill_hooks(manifest["name"])
    assert not prompt("primary")
    assert not delivered("third")


@pytest.mark.parametrize(
    ("text", "message", "wanted"),
    [
        ("录屏已保存到 out/demo.MP4", "进展如何", True),
        ("成品 out/对比 图.png已导出", "说说结果", True),
        ("交付 dashboard.svg", "纯文字说明", False),
        ("交付 dashboard.svg", "只返回 JSON", False),
        ("交付 dashboard.svg", "不要展示图片", False),
        ("举例 image.png", "解释语法", False),
        ("已生成 out/logo.png.bak", "汇报", False),
        ("交付 report.txt", "汇报", False),
    ],
)
def test_visual_hint_only_for_successful_relevant_outputs(text, message, wanted):
    hook = import_module("plugins.artifacts-manager.hooks.visual_delivery").hook
    ctx = {
        "current_role": "primary",
        "message": message,
        "tool_name_native": "read",
        "tool_result": {"success": True, "content": text},
    }
    assert bool(hook("PostToolUse", ctx)) == wanted
    assert not hook("PostToolUse", dict(ctx, current_role="subagent"))
    assert not hook("PostToolUse", dict(ctx, tool_result={"success": False, "content": text}))


@pytest.mark.parametrize(
    ("script", "wanted"),
    [
        ("python3 - <<'PY'\n    page.screenshot(path=\".verify/private.png\")\nPY", True),
        ('await page.locator("#chart").screenshot(path=target)', True),
        ('await page.screenshot({path: "preview.png"})', True),
        ('ctx = browser.new_context(record_video_dir="capture")', True),
        ("const ctx = await browser.newContext({ recordVideo: { dir: dir } })", True),
        ("await page.screenshot()", False),
        ("# page.screenshot(path=target)", False),
        ("grep 'page.screenshot(path=target)' test.py", False),
        ("cat preview.png", False),
    ],
)
def test_visual_hint_checks_capture_calls_when_stdout_has_no_path(script, wanted):
    hook = import_module("plugins.artifacts-manager.hooks.visual_delivery").hook
    ctx = {
        "current_role": "primary",
        "tool_name_native": "bash",
        "args": {"command": script},
        "tool_result": {"success": True, "content": "ALL CHECKS PASSED"},
    }
    hint = hook("PostToolUse", ctx)
    assert bool(hint) == wanted
    assert "private.png" not in hint and "ALL CHECKS" not in hint
    assert not hook("PostToolUse", dict(ctx, message="请勿截图和录屏"))
    assert hook("PostToolUse", dict(ctx, tool_name_native="programmatic", args={"code": script})) == hint
    assert not hook("PostToolUse", dict(ctx, message="只返回 JSON"))
    assert not hook("PostToolUse", dict(ctx, tool_result={"success": False}))
    assert not hook("PostToolUse", dict(ctx, tool_name_native="read"))


def test_visual_hint_for_write_uses_target_and_ignores_file_body():
    hook = import_module("plugins.artifacts-manager.hooks.visual_delivery").hook
    ctx = {"current_role": "primary", "tool_name_native": "write", "tool_result": {"success": True}}
    assert hook("PostToolUse", dict(ctx, file="out/chart.svg"))
    assert not hook("PostToolUse", dict(ctx, file="notes.md", args={"content": "成品 screenshot.png"}))


def test_media_references_in_both_protocols(tmp_path):
    from plugins.session_backend.core.conversation.message_content import (
        messages_to_api,
        messages_to_responses_input,
    )

    image, video = tmp_path / "趋势.png", tmp_path / "演示.MP4"
    for path in (image, video):
        path.write_bytes(b"fixture")
    r = _mod._show_impl(_ctx(tmp_path), paths=[image.name, video.name, "不存在.png"])
    msg = {"role": "tool", "tool_call_id": "show", "content": r.content, "artifacts": r.artifacts}
    chat = messages_to_api([msg], supports_vision=False)[0]["content"]
    responses = messages_to_responses_input([msg], supports_vision=False)[0][0]["output"]
    assert chat == responses
    assert f"![预览]({image.as_posix()})" in chat
    assert f"[播放视频]({video.as_posix()})" in chat
    assert chat.count("![") == 1 and "跳过 1 项" in chat
    assert [item["path"] for item in r.artifacts] == [str(image), str(video)]


def test_inline_guide_and_source_reads_dont_request_recording(monkeypatch):
    mod = import_module("plugins.artifacts-manager.hooks.visual_delivery")
    hook = mod.hook
    monkeypatch.setattr(mod, "_visual_preference", lambda: True)
    ctx = dict(current_role="primary", tool_result={"success": True, "content": "已生成 motion.webm"})
    guide = hook("BuildSystemPrompt", ctx)
    for key in ("简单 UI", "visualization", "行内", "html", "widget", "复杂独立成品"):
        assert key in guide
    assert "首版界面一旦能运行" not in guide
    assert not hook("PostToolUse", dict(ctx, tool_name_native="read", file="examples.py"))
    assert not hook("PostToolUse", dict(ctx, tool_name_native="programmatic", args={"code": "return tools.read(args)"}))
    assert not hook("PostToolUse", dict(ctx, tool_name_native="capture_preview", message="行内展示就行"))
