# -*- coding: utf-8 -*-
"""builtin 市场源跟随版本默认值同步（_ensure_defaults 回归）。

背景：默认源 URL 随主程序线调整（pyside6 线切 drifox-plugins/pyside6 分支）后，
旧版 _ensure_defaults 只按 name 追加缺失 builtin 源、不覆盖已有条目，存量用户的
sources.json 永远锁死旧 URL，市场清单/图标/安装全部走错分支。
四用例：存量旧 URL 同步更新、用户自定义源不动、已是新值幂等不重写、
文件不存在写入全部默认源。全程 tmp_path，零网络。
"""
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN_MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
if str(PLUGIN_MARKETPLACE) not in sys.path:
    sys.path.insert(0, str(PLUGIN_MARKETPLACE))

# 唯一包名加载 plugin-marketplace/ui（避免与其他插件的 ui 包抢占 sys.modules["ui"]）
if "pm_ui_sync" not in sys.modules:
    _pkg = types.ModuleType("pm_ui_sync")
    _pkg.__path__ = [str(PLUGIN_MARKETPLACE / "ui")]
    _pkg.__package__ = "pm_ui_sync"
    sys.modules["pm_ui_sync"] = _pkg

from pm_ui_sync import marketplace_manager as mm  # noqa: E402

MarketplaceSourceManager = mm.MarketplaceSourceManager

# 官方源默认 URL（当前版本应指向 main 分支）
OFFICIAL_DEFAULT_URL = "https://raw.githubusercontent.com/martin98-afk/drifox-plugins/pyside6/marketplace.json"


def _make_mgr(tmp_path: Path) -> MarketplaceSourceManager:
    """__new__ 绕过 __init__，手动挂最小依赖（同 test_c1_marketplace_source_allowlist 模式）"""
    mgr = MarketplaceSourceManager.__new__(MarketplaceSourceManager)
    sources_dir = tmp_path / "user-custom" / "marketplaces"
    sources_dir.mkdir(parents=True, exist_ok=True)
    mgr._sources_file = sources_dir / "sources.json"
    mgr._cache_dir = tmp_path / "cache" / "marketplaces"
    mgr._status_file = mgr._cache_dir / "status.json"
    mgr._fetch_status = {}
    return mgr


def _read_sources(mgr: MarketplaceSourceManager) -> list:
    return json.loads(mgr._sources_file.read_text(encoding="utf-8-sig"))


def _url_of(sources: list, name: str) -> str:
    for s in sources:
        if s.get("name") == name:
            return s["source"].get("url", "")
    return ""


def test_stale_builtin_source_synced_to_default(tmp_path):
    """存量 sources.json 里 builtin 源锁死旧 URL → 启动即同步为当前默认。"""
    mgr = _make_mgr(tmp_path)
    legacy = [
        {
            "name": "drifox-official",
            "source": {"source": "url", "url": "https://raw.githubusercontent.com/martin98-afk/drifox-plugins/pyside6/marketplace.json"},
            "auto_update": True,
            "builtin": True,
        },
    ]
    mgr._sources_file.write_text(json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")
    mgr._ensure_defaults()
    sources = _read_sources(mgr)
    assert _url_of(sources, "drifox-official") == OFFICIAL_DEFAULT_URL
    assert sources[0]["name"] == "drifox-official"  # 顺序保留


def test_user_custom_source_untouched(tmp_path):
    """用户自定义源（builtin 非真）即使同名默认源存在也不被覆盖；缺失默认源照常追加。"""
    mgr = _make_mgr(tmp_path)
    legacy = [
        {
            "name": "drifox-official",
            "source": {"source": "url", "url": "https://example.com/my-own-market.json"},
            "auto_update": False,
            "builtin": False,
        },
    ]
    mgr._sources_file.write_text(json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")
    mgr._ensure_defaults()
    sources = _read_sources(mgr)
    assert _url_of(sources, "drifox-official") == "https://example.com/my-own-market.json"
    names = [s["name"] for s in sources]
    # 缺失的 builtin 默认源仍被补齐
    assert "drifox-official" in names
    assert len([n for n in names if n == "drifox-official"]) == 1


def test_idempotent_when_already_current(tmp_path):
    """源已是当前默认值 → 幂等，不产生多余写回（文件内容不变）。"""
    mgr = _make_mgr(tmp_path)
    current = [
        {
            "name": "drifox-official",
            "source": {"source": "url", "url": OFFICIAL_DEFAULT_URL},
            "auto_update": True,
            "builtin": True,
        },
        *mm._default_sources()[1:],
    ]
    mgr._sources_file.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    before = mgr._sources_file.read_text(encoding="utf-8-sig")
    mgr._ensure_defaults()
    assert mgr._sources_file.read_text(encoding="utf-8-sig") == before


def test_missing_file_writes_all_defaults(tmp_path):
    """文件不存在 → 写入全部默认源（现仅社区源，系统源已下线）。"""
    mgr = _make_mgr(tmp_path)
    mgr._ensure_defaults()
    sources = _read_sources(mgr)
    assert _url_of(sources, "drifox-official") == OFFICIAL_DEFAULT_URL
    assert len(sources) == len(mm._default_sources())
    assert "drifox-system" not in [s["name"] for s in sources]

def test_retired_builtin_source_removed(tmp_path):
    """存量 drifox-system 内置源 → 启动即移除；用户自建同名非 builtin 源保留。"""
    mgr = _make_mgr(tmp_path)
    legacy = [
        {
            "name": "drifox-official",
            "source": {"source": "url", "url": OFFICIAL_DEFAULT_URL},
            "auto_update": True,
            "builtin": True,
        },
        {
            "name": "drifox-system",
            "source": {
                "source": "url",
                "url": "https://raw.githubusercontent.com/martin98-afk/DriFox/master/marketplace.json",
            },
            "auto_update": True,
            "builtin": True,
        },
        {
            "name": "drifox-system",
            "source": {"source": "url", "url": "https://example.com/custom-system.json"},
            "auto_update": False,
            "builtin": False,
        },
    ]
    mgr._sources_file.write_text(json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")
    mgr._ensure_defaults()
    sources = _read_sources(mgr)
    system_entries = [s for s in sources if s.get("name") == "drifox-system"]
    # builtin 条目被清，用户自建同名非 builtin 条目保留
    assert len(system_entries) == 1
    assert system_entries[0]["builtin"] is False
    assert system_entries[0]["source"]["url"] == "https://example.com/custom-system.json"

def test_retired_source_removal_persisted_without_other_change(tmp_path):
    """只有下线源需要清理（无缺失/无 URL 漂移）也要写回，避免每次启动重复处理。"""
    mgr = _make_mgr(tmp_path)
    legacy = [
        {
            "name": "drifox-official",
            "source": {"source": "url", "url": OFFICIAL_DEFAULT_URL},
            "auto_update": True,
            "builtin": True,
        },
        {
            "name": "drifox-system",
            "source": {
                "source": "url",
                "url": "https://raw.githubusercontent.com/martin98-afk/DriFox/master/marketplace.json",
            },
            "auto_update": True,
            "builtin": True,
        },
    ]
    mgr._sources_file.write_text(json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")
    mgr._ensure_defaults()
    assert [s["name"] for s in _read_sources(mgr)] == ["drifox-official"]


def test_official_branch_follows_build_variant(tmp_path, monkeypatch):
    """官方清单分支随 build_variant：pyqt5 → main，pyside6 → pyside6。

    直接 monkeypatch _official_plugin_branch（分支解析细节由
    test_official_plugin_branch_mapping 覆盖），只验证 _default_sources
    的分支拼接与存量同步行为。
    """
    for want_branch in ("main", "pyside6"):
        monkeypatch.setattr(mm, "_official_plugin_branch", lambda wb=want_branch: wb)
        sources = mm._default_sources()
        url = _url_of(sources, "drifox-official")
        assert f"/drifox-plugins/{want_branch}/marketplace.json" in url
        # 存量锁死另一分支 URL 的用户也会被同步到当前变体分支
        stale_branch = "main" if want_branch == "pyside6" else "pyside6"
        mgr = _make_mgr(tmp_path / want_branch)
        stale = [
            {
                "name": "drifox-official",
                "source": {
                    "source": "url",
                    "url": f"https://raw.githubusercontent.com/martin98-afk/drifox-plugins/{stale_branch}/marketplace.json",
                },
                "auto_update": True,
                "builtin": True,
            },
        ]
        mgr._sources_file.write_text(json.dumps(stale, ensure_ascii=False, indent=2), encoding="utf-8")
        mgr._ensure_defaults()
        assert f"/drifox-plugins/{want_branch}/marketplace.json" in _url_of(_read_sources(mgr), "drifox-official")


def test_official_plugin_branch_mapping(monkeypatch):
    """真实映射链路：caps_for("config.read")("build_variant") → 分支名；
    无该键 / read 不可用 / 抛异常一律兜底 pyside6（本分支 config.build_variant
    缺省即 pyside6；兜底到 main 会把 PyQt5 插件装进 PySide6 版本）。"""
    try:
        import app.plugins.sdk as sdk
    except Exception as e:  # pragma: no cover - 环境缺 app 包时跳过
        pytest.skip(f"app.plugins.sdk 不可导入: {e}")

    fake = {"build_variant": "pyside6"}
    monkeypatch.setattr(
        sdk, "caps_for", lambda cap: (lambda key: fake.get(key)) if cap == "config.read" else None
    )
    assert mm._official_plugin_branch() == "pyside6"

    fake.clear()  # 无 build_variant 键 → 兜底 pyside6
    assert mm._official_plugin_branch() == "pyside6"

    monkeypatch.setattr(
        sdk,
        "caps_for",
        lambda cap: (_ for _ in ()).throw(RuntimeError("capability pool unavailable")),
    )
    assert mm._official_plugin_branch() == "pyside6"
