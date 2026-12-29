# -*- coding: utf-8 -*-
"""show_artifacts 工具回归（plugins/artifacts-manager/tools/show_artifacts.py）"""

import sys
from importlib import import_module
from pathlib import Path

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

    from plugins.conversation_engine.core.hooks.hook_manager import HookManager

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

    guide = prompt("primary")
    assert all(word in guide for word in ("主动", "进展", "最终", "真实截图", "敏感", "纯文字", "JSON"))
    assert "绝对路径" in guide and "![" in guide and ".mp4" in guide and "show_artifacts" in guide
    assert not prompt("subagent")
    manager.unregister_skill_hooks(manifest["name"])
    assert not prompt("primary")


def test_media_references_in_both_protocols(tmp_path):
    from plugins.conversation_engine.core.conversation.message_content import (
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
