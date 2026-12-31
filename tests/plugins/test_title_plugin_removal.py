# -*- coding: utf-8 -*-
"""宿主标题编排：三处触发收敛 + 旧符号清零。"""

import ast
from pathlib import Path

import pytest

from tests.main_window_source import window_paths

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def window_sources():
    """覆盖主模块与实际挂载的会话混入，包含模块级遗留代码。"""
    return [path.read_text(encoding="utf-8") for path in window_paths()]


def test_title_request_event_contract(window_sources):
    """三处触发点统一调 _publish_title_request，publish 只有一处。"""
    triggers = 0
    publishes = []
    for source in window_sources:
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr == "_publish_title_request":
                triggers += 1
            elif (
                node.func.attr == "publish"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == "title.request"
            ):
                publishes.append({kw.arg for kw in node.keywords})
    assert triggers == 3
    assert len(publishes) == 1
    assert {"window_id", "session_id", "messages", "fallback"} <= publishes[0]


def test_topic_summary_module_removed():
    assert not (ROOT / "plugins/model_backend/inference/topic_summary.py").exists()


def test_main_widget_no_legacy_title_symbols(window_sources):
    src = "\n".join(window_sources)
    for symbol in (
        "_maybe_generate_topic_summary",
        "_on_topic_summary_generated",
        "_topic_summary_ready",
        "_topic_summary_cancelled",
        "_handle_title_gen_command",
        "_update_title_gen_param_description",
        "_on_title_gen_model_config_changed",
        "TopicSummaryTask",
        "llm_title_gen_default_model",
    ):
        assert symbol not in src, symbol


def test_config_key_removed():
    # 全局 ConfigItem 已删；迁移函数里保留的旧键字面量是兼容锚点，不算残留。
    src = (ROOT / "plugins/foundation/utils/config.py").read_text(encoding="utf-8")
    assert 'ConfigItem("LLM", "TitleGenDefaultModel"' not in src
    assert "llm_title_gen_default_model" not in src


def test_title_gen_command_unregistered(window_sources):
    assert all('"title-gen"' not in src for src in window_sources)
