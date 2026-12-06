# -*- coding: utf-8 -*-
"""欢迎卡片「助手」tab（welcome_panel）渲染回归。

覆盖三条线上口径：
1. 上预览 / 下助手条的结构与动作属性齐全；
2. 记忆/经验开关只管注入 —— 关闭后预览照常渲染，只多一条状态说明；
3. 记忆三段（全局 / 项目 / 日志）同屏渲染，靠 radio 切换，不各自缺失。
"""

import importlib.util
import sys
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "assistant_hub"


@pytest.fixture(scope="module")
def hub():
    """按插件运行时的方式加载 assistant_hub_manager（固定模块名）。"""
    spec = importlib.util.spec_from_file_location(
        "assistant_hub_manager", PLUGIN_DIR / "assistant_manager.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["assistant_hub_manager"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def panel(hub, tmp_path):
    hub.AssistantManager.reset_instance()
    mgr = hub.AssistantManager.get_instance(root_dir=str(tmp_path / "hub"))
    a = mgr.create("测试助手")
    workdir = tmp_path / "proj"
    workdir.mkdir()
    mgr.append_memory_entry(a.id, "工程方法论", "第一条记忆内容")
    mgr.write_project_memory(a.id, str(workdir), "# 项目动态沉淀\n## 测试与工具链\n- 项目条目内容\n")
    mgr.append_daily(a.id, str(workdir), "日志正文", date="2026-12-04", summary="日志摘要内容")
    mgr.experience_record(a.id, "诊断方法论", "一条经验内容")

    sys.path.insert(0, str(PLUGIN_DIR / "ui"))
    import welcome_panel

    importlib.reload(welcome_panel)
    ctx = {"window_id": "w-test", "project_root": str(workdir), "project_name": "proj"}
    welcome_panel.remember_selection("w-test", a.id)
    yield welcome_panel, mgr, a, ctx
    hub.AssistantManager.reset_instance()


def test_layout_and_actions(panel):
    mod, mgr, a, ctx = panel
    html = mod.render_welcome_panel(ctx)
    assert 'class="ah2-grid"' in html
    assert html.count('class="ah2-pn"') == 2
    # 三段记忆都在同一份 HTML 里，radio 切换
    for pane in ("ah2-pg", "ah2-pp", "ah2-pd"):
        assert f'class="ah2-pane {pane}"' in html
    assert f'data-type="{mod.ACTION_SELECT}" data-content="{a.id}"' in html
    assert f'data-content="{a.id}|memory"' in html
    assert f'data-content="{a.id}|experience"' in html
    assert "用 测试助手 对话" in html


def test_memory_preview_three_scopes(panel):
    mod, mgr, a, ctx = panel
    html = mod.render_welcome_panel(ctx)
    assert "第一条记忆内容" in html
    assert "项目条目内容" in html
    assert "日志摘要内容" in html
    assert "一条经验内容" in html


def test_switch_only_affects_injection(panel):
    mod, mgr, a, ctx = panel
    mgr.reload_from_disk()
    a = mgr.get(a.id)
    a.memory_enabled = False
    a.experience_enabled = False
    mgr.update(a)

    html = mod.render_welcome_panel(ctx)
    # 关闭后条目照常可见
    assert "第一条记忆内容" in html
    assert "一条经验内容" in html
    # 开关落到 off 态并带说明
    assert html.count("ah2-sw off") == 2
    assert html.count("已关闭 · 不注入对话") >= 2
