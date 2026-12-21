# -*- coding: utf-8 -*-
"""项目行状态摘要：聚合口径接线与样式（前端无 JS 测试宿主，按既有 view.js/css 断言方式）。"""

from pathlib import Path

UI_DIR = Path(__file__).resolve().parents[2] / "plugins" / "history-manager" / "ui"


def _read(name: str) -> str:
    return (UI_DIR / name).read_text(encoding="utf-8")


def test_project_state_counts_wired_from_rows_to_project_item():
    js = _read("view.js")
    assert "function projectStateCounts()" in js
    assert "const countsByProject = projectStateCounts();" in js
    assert "pushProjectRows(pinnedRows, project, groups.get(project), countsByProject.get(project));" in js
    assert "runCount: counts ? counts.running : 0" in js
    # 状态增量推送（applyStatePatch）也要重算项目计数，否则运行时状态变化不刷新摘要
    assert "const countsByProject = stateChanged ? projectStateCounts() : null;" in js
    assert "return {...item, runCount, waitCount, errCount};" in js


def test_project_state_badge_rendered_and_hidden_on_hover():
    js = _read("view.js")
    css = _read("view.css")
    assert "const summary = projectCountBadge(item);" in js
    assert "node.append(summary);" in js
    # 摘要符号用独立 .state-dot（不挂 .run-state，避免被 Qt 覆盖层按 14px 帧重画）
    assert "el('span', 'state-dot')" in js
    assert ".tree-body .project-state-counts" in css
    assert ".project:hover > .project-state-counts" in css
    assert ".project:focus-within > .project-state-counts" in css
    assert ".tree-body .state-count.waiting .state-dot { background: #f59e0b; }" in css
    assert ".tree-body .state-count.error .state-dot { background: var(--danger); }" in css
