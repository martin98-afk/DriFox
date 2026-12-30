"""打包路径配置回归测试：防止 editable 子包再次漏出 PyInstaller pathex 或引用已删除资产。"""

import platform
import runpy
from importlib.machinery import PathFinder
from pathlib import Path

import build

ROOT = Path(build.base_dir).resolve()


def test_analysis_pathex_resolves_workspace_packages_without_pth():
    """PyInstaller 静态分析只看 pathex 文件路径，不执行 .pth 里的 MetaPathFinder。"""
    pathex = build._analysis_pathex(ROOT)
    assert str(ROOT) in pathex

    for pkg in ("drifox_zero", "fox_runtime"):
        spec = PathFinder.find_spec(pkg, pathex)
        assert spec is not None, f"pathex={pathex} 在纯文件系统查找下找不到 {pkg}"
        locations = [Path(p) for p in (spec.submodule_search_locations or ())]
        assert any((loc / "__init__.py").is_file() for loc in locations)


def test_release_spec_uses_analysis_pathex_and_main():
    spec_text = (ROOT / "Drifox-release.spec").read_text(encoding="utf-8")
    assert "_analysis_pathex(root)" in spec_text
    assert "bundle_data" in spec_text


def test_packaged_webview_check_does_not_load_removed_webview2_bridge():
    """libdrifox_browser_webview2 / dll 已随 browser-webview2 移除，打包检查不能再找它。"""
    text = (ROOT / "tools/check_packaged_webview.py").read_text(encoding="utf-8")
    assert "libdrifox_browser_webview2" not in text
    assert "drifox_browser_webview2" not in text
    assert "webview2" not in text.lower()
    # 保留核心打包资产断言
    assert 'servo-scrollbars.js' in text
    assert "servo_host_path" in text


def test_packaged_wasi_helpers_available_next_to_the_process_loader():
    for name in ("_service_worker.py", "_entrypoint.py"):
        source = f"drifox-zero/drifox_zero/loaders/{name}"
        assert (source, "drifox_zero/loaders") in build.bundle_data
        assert (ROOT / source).is_file()


def test_windows_package_includes_notification_player_and_wavs(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    windows = runpy.run_path(str(ROOT / "build.py"))
    assert "winsound" in windows["_hidden_imports"]
    sounds = "plugins/qt_frontend/resources/sounds"
    assert (sounds, sounds) in windows["bundle_data"]
