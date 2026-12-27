"""对真实分发目录和引擎做边界检查，白盒测试可以直接检查被测插件。"""

from pathlib import Path

import pytest

from tools.eol_guard import write_text_keep_eol
from tools.plugin_import_guard import scan

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_kernel_and_plugins_respect_boundaries():
    assert not (PROJECT_ROOT / "app").exists()
    assert (PROJECT_ROOT / "drifox-zero/drifox_zero/__init__.py").is_file()
    report = scan(PROJECT_ROOT)
    assert not report.errors, report.errors
    assert not report.violations, report.locations


def test_scanner_catches_injected_violation(tmp_path):
    engine = tmp_path / "drifox-zero/drifox_zero"
    engine.mkdir(parents=True)
    write_text_keep_eol(engine / "bad.py", "import json\nfrom plugins.anything import private\n")
    write_text_keep_eol(engine / "clean.py", "from .context import Context\n")
    report = scan(tmp_path)
    assert report.by_plugin == {"drifox_zero": {"plugins.anything": 1}}
    assert "bad.py:2" in report.locations[0]


def _ci_workflow_texts() -> list:
    wf_dir = PROJECT_ROOT / ".github" / "workflows"
    if not wf_dir.exists():
        return []
    return [p.read_text(encoding="utf-8", errors="replace") for p in sorted(wf_dir.glob("*.y*ml"))]


def test_arch_guard_registered_in_ci():
    """CI 若运行 pytest 测试套件则须包含本守卫；无 CI/CI 不跑 pytest 则跳过（不强造基建）。"""
    texts = _ci_workflow_texts()
    if not texts:
        pytest.skip("项目无 .github/workflows CI 配置，守卫仅在本地/手动 pytest 生效")
    joined = "\n".join(texts)
    if "pytest" not in joined:
        pytest.skip(
            "现有 CI workflows 不运行 pytest 测试套件（仅 marketplace/release 任务），"
            "守卫暂无 attach 点；接入测试流水线时须包含 tests/test_arch_boundaries.py"
        )
    assert "arch_boundaries" in joined, "CI 已运行 pytest 但未包含架构守卫（tests/test_arch_boundaries.py）"
