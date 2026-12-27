# -*- coding: utf-8 -*-
"""message_content custom 块测试"""

from plugins.conversation_engine.core.conversation.message_content import (
    content_to_markdown,
    ensure_content_blocks,
    group_messages_for_display,
    messages_to_api,
)


def test_compaction_checkpoint_is_a_render_only_expandable_history_card():
    messages = [{"role": "user", "content": "接着做"}]
    batches = group_messages_for_display(
        messages,
        compaction_cache={
            "active": True,
            "summary_message": {"content": "目标：完成上下文压缩\n待办：补充测试"},
        },
    )

    assert batches[0][0]["_compaction_record"] is True
    assert batches[0][0]["role"] == "assistant"
    assert "<details" in batches[0][0]["content"]
    assert "目标：完成上下文压缩" in batches[0][0]["content"]
    assert messages == [{"role": "user", "content": "接着做"}]


def test_inactive_compaction_checkpoint_adds_no_history_card():
    batches = group_messages_for_display(
        [{"role": "user", "content": "hello"}],
        compaction_cache={"active": False, "summary_message": {"content": "old summary"}},
    )

    assert len(batches) == 1
    assert batches[0][0]["content"] == "hello"


def test_compaction_record_distinguishes_summary_and_physical_tool_clips():
    batches = group_messages_for_display(
        [{"role": "user", "content": "继续"}],
        compaction_cache={
            "active": True,
            "summary_message": {"content": "模型保留的目标"},
            "state": {"summarized_count": 4, "note": "会话压缩 · 模型摘要"},
            "clips": {"limits": [[3, 100], [5, 200]]},
            "pipeline_stats": [{"label": "工具结果截断", "saved_tokens": 300, "note": "按预算保留"}],
        },
    )

    content = batches[0][0]["content"]
    assert "模型摘要" in content
    assert "截断 2 个工具结果" in content
    assert "处理步骤" in content
    assert "节省 300 tokens" in content


def test_tool_call_reasoning_content_is_preserved_when_explicitly_empty():
    messages = [
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read", "arguments": "{}"},
                }
            ],
        }
    ]

    api_message = messages_to_api(messages)[0]

    assert "reasoning_content" in api_message
    assert api_message["reasoning_content"] == ""


def test_tool_call_reasoning_content_can_be_required_for_deepseek_compatibility():
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read", "arguments": "{}"},
                }
            ],
        }
    ]

    api_message = messages_to_api(messages, requires_reasoning_content=True)[0]

    assert api_message["reasoning_content"] == ""


def test_ensure_content_blocks_recognizes_custom():
    """识别 custom 块"""
    blocks = ensure_content_blocks(
        [
            {"type": "custom", "custom_type": "plugin_marketplace", "data": {"x": 1}},
            {"type": "text", "text": "hello"},
        ]
    )
    assert len(blocks) == 2
    assert blocks[0]["type"] == "custom"
    assert blocks[0]["custom_type"] == "plugin_marketplace"
    assert blocks[0]["data"] == {"x": 1}


def test_content_to_markdown_renders_custom_via_registry():
    """content_to_markdown 调用注册渲染器

    注意：``UIPluginRegistry.reset()`` 会把单例本身置为 ``None``，下一次
    ``get_instance()`` 会得到全新实例。因此 reset 后必须重新
    ``get_instance()``，否则后续注册会落到旧实例上，而 ``content_to_markdown``
    内部再次 ``get_instance()`` 时拿到的是全新空实例，导致无法命中注册器。
    """
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    reg = UIPluginRegistry.get_instance()
    reg.reset()
    # reset() 会把单例置 None，需重新拿一次
    reg = UIPluginRegistry.get_instance()
    reg.register_content_renderer(
        plugin_name="test", type_name="my_chart", render_func=lambda d, c: f"<chart>{d['title']}</chart>", priority=1
    )

    try:
        blocks = [{"type": "custom", "custom_type": "my_chart", "data": {"title": "T"}}]
        from plugins.qt_frontend.messages import content_to_markdown as render_desktop

        assert content_to_markdown(blocks) == "[自定义内容块: my_chart]"
        md = render_desktop(blocks)
        assert "<chart>T</chart>" in md
    finally:
        # 用与 reset 等价的清理：这里直接重置（reset() 会再次清单例，
        # 但下一个测试会在第一次 get_instance() 时获得新实例）
        reg = UIPluginRegistry.get_instance()
        reg.reset()


def test_content_to_markdown_fallback_for_unregistered_type():
    """未注册的 custom_type 降级为占位文本"""
    blocks = [{"type": "custom", "custom_type": "unknown", "data": {}}]
    md = content_to_markdown(blocks)
    assert "unknown" in md


def test_large_tool_preview_preserves_complete_json_values_inside_first_field():
    import orjson

    from plugins.conversation_engine.core.conversation.message_content import _safe_truncate_json_array_or_object, content_to_markdown

    # 特殊字符都在字符串内，显示预算可能落在引号或转义符中间。
    data = {"rows": [{"label": '键",]}\\', "i": i} for i in range(5000)]}
    encoded = orjson.dumps(data).decode()
    for limit in (2, 8, 9, 10, 24, 31, 250, 50000):
        preview = _safe_truncate_json_array_or_object(encoded, limit)
        assert len(preview) <= limit
        visible = orjson.loads(preview).get("rows", [])
        assert visible == data["rows"][: len(visible)]
    block = {"type": "tool_result", "name": "bulk", "arguments": {"payload": data}, "result": "结果"}
    protocol = content_to_markdown([block])
    args_line = next(line for line in protocol.splitlines() if line.startswith("args: "))
    visible = orjson.loads(args_line[6:])["payload"]["rows"]
    assert 0 < len(visible) < len(data["rows"])
    assert visible == data["rows"][: len(visible)] and len(data["rows"]) == 5000
    assert _safe_truncate_json_array_or_object("[1,2,333]", 5) == "[1,2]"


def test_tool_preview_orders_short_fields_without_formatting_the_only_container():
    import orjson

    class Rows(list):
        def __str__(self):
            raise AssertionError("单一结构化参数无需转换为 Python 字符串")

    args = {"rows": Rows([{"qty": 3}]), "description": "long text", "path": "x"}
    block = {"type": "tool_result", "name": "bulk", "arguments": args}
    line = next(line for line in content_to_markdown([block]).splitlines() if line.startswith("args: "))
    decoded = orjson.loads(line[6:])
    assert list(decoded) == ["path", "description", "rows"]
    assert decoded["rows"] == [{"qty": 3}]
