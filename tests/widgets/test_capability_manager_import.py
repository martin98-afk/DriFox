# -*- coding: utf-8 -*-
"""能力管理 · 从其他 agent 配置导入（MCP / 技能）测试。"""

import json
from importlib import import_module
from pathlib import Path
from unittest.mock import MagicMock, patch

importers = import_module("plugins.capability-manager.ui.importers")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ──────────────────────── MCP 扫描 ────────────────────────


def test_scan_mcp_sources_normalizes_and_masks(tmp_path):
    home = tmp_path
    _write(
        home / ".claude.json",
        json.dumps({"mcpServers": {"fs": {"command": "npx", "args": ["-y", "server-fs"]}}}),
    )
    _write(
        home / ".claude" / "settings.json",
        json.dumps(
            {
                "mcpServers": {
                    "fs": {"command": "npx", "args": ["-y", "server-fs-v2"]},
                    "gh": {
                        "command": "docker",
                        "args": ["run", "ghcr.io/gh"],
                        "env": {"GITHUB_TOKEN": "secret-value-123"},
                    },
                }
            }
        ),
    )
    _write(
        home / ".cursor" / "mcp.json",
        json.dumps(
            {
                "mcpServers": {
                    "pg": {"url": "https://user:pass@db.local/mcp", "headers": {"Authorization": "Bearer x"}}
                }
            }
        ),
    )
    _write(
        home / ".codex" / "config.toml",
        '[mcp_servers.fetch]\ncommand = "uvx"\nargs = ["mcp-server-fetch"]\n',
    )
    _write(
        home / ".config" / "opencode" / "opencode.json",
        json.dumps(
            {
                "mcp": {
                    "local1": {"type": "local", "command": ["node", "srv.js"]},
                    "remote1": {"type": "remote", "url": "https://r.example/mcp"},
                }
            }
        ),
    )

    res = importers.scan_mcp_sources(home=home, env={}, platform_name="linux", existing_names={"fetch"})
    by_name = {c["name"]: c for c in res["candidates"]}
    assert {"fs", "gh", "pg", "fetch", "local1", "remote1"}.issubset(by_name)

    # settings.json 同名覆盖 .claude.json
    assert by_name["fs"]["detail"] == "npx -y server-fs-v2"
    assert by_name["gh"]["transport"] == "stdio"
    assert by_name["gh"]["meta"] == "env: GITHUB_TOKEN"
    # 公开候选不得含明文密钥
    assert "secret-value-123" not in json.dumps({"c": res["candidates"]}, ensure_ascii=False)
    # URL 里的凭据打码
    assert by_name["pg"]["transport"] == "http"
    assert by_name["pg"]["detail"] == "https://••••@db.local/mcp"
    assert by_name["pg"]["meta"] == "headers: Authorization"
    assert by_name["fetch"]["exists"] is True
    assert by_name["local1"]["detail"] == "node srv.js"
    assert by_name["remote1"]["transport"] == "http"

    full = res["_full"][by_name["gh"]["id"]]
    assert full["env"] == {"GITHUB_TOKEN": "secret-value-123"}

    sources = {s["kind"]: s for s in res["sources"]}
    assert sources["claude-code"]["exists"] and sources["claude-code"]["count"] == 1
    assert sources["claude-code-settings"]["count"] == 2
    assert sources["cursor-global"]["count"] == 1
    assert sources["codex"]["count"] == 1
    assert sources["opencode"]["count"] == 2
    assert sources["claude-desktop"]["exists"] is False


def test_scan_mcp_reports_parse_error(tmp_path):
    _write(tmp_path / ".cursor" / "mcp.json", "{not json")
    res = importers.scan_mcp_sources(home=tmp_path, env={}, platform_name="linux")
    src = {s["kind"]: s for s in res["sources"]}["cursor-global"]
    assert src["exists"] is True
    assert "JSON" in src["error"]
    assert res["candidates"] == []


# ──────────────────────── 技能扫描 ────────────────────────


def test_scan_skill_sources_shapes_and_conflicts(tmp_path):
    home = tmp_path
    _write(
        home / ".claude" / "skills" / "commit-helper" / "SKILL.md",
        "---\nname: commit-helper\ndescription: 按 Conventional Commits 写提交信息\n---\n# body\n",
    )
    _write(
        home / ".claude" / "skills" / "deploy-check.md",
        "---\nname: deploy-check\ndescription: 部署前检查\n---\nbody",
    )
    (home / ".claude" / "skills" / ".hidden").mkdir()

    res = importers.scan_skill_sources(home=home, existing_names={"commit-helper"})
    by_name = {c["name"]: c for c in res["candidates"]}
    assert set(by_name) == {"commit-helper", "deploy-check"}
    assert by_name["commit-helper"]["shape"].startswith("目录")
    assert by_name["commit-helper"]["exists"] is True
    assert by_name["deploy-check"]["shape"].startswith("单文件")
    assert by_name["deploy-check"]["detail"] == "部署前检查"

    sources = {s["kind"]: s for s in res["sources"]}
    assert sources["claude-user"]["count"] == 2
    assert sources["pi-user"]["exists"] is False

    full = res["_full"][by_name["deploy-check"]["id"]]
    assert full["shape"] == "file"


# ──────────────────────── 导入执行 ────────────────────────


class _FakePM:
    def __init__(self, servers=None, fail=()):
        self.servers = list(servers or [])
        self.added = []
        self.fail = set(fail)

    def is_initialized(self):
        return True

    def get_mcp_servers(self):
        return [dict(s) for s in self.servers]

    def add_mcp_server(self, name, data):
        if name in self.fail:
            raise RuntimeError("boom")
        self.added.append((name, data))
        self.servers.append({"name": name})


def test_import_mcp_candidates(tmp_path):
    home = tmp_path
    _write(
        home / ".cursor" / "mcp.json",
        json.dumps({"mcpServers": {"fs": {"command": "npx", "args": ["-y", "fs"]}, "dup": {"command": "x"}}}),
    )
    scan = importers.scan_mcp_sources(home=home, env={}, platform_name="linux", existing_names={"dup"})
    by_name = {c["name"]: c for c in scan["candidates"]}

    pm = _FakePM(servers=[{"name": "dup"}], fail={"fs-fail"})
    res = importers.import_mcp_candidates(
        scan["_full"], [by_name["fs"]["id"], by_name["dup"]["id"]], pm
    )
    assert (res["imported"], res["skipped"], res["failed"]) == (1, 1, 0)
    name, data = pm.added[0]
    assert name == "fs"
    assert data["type"] == "stdio" and data["command"] == "npx" and data["args"] == ["-y", "fs"]
    assert data["enabled"] is True


def test_import_mcp_candidates_failure_recorded(tmp_path):
    home = tmp_path
    _write(home / ".cursor" / "mcp.json", json.dumps({"mcpServers": {"bad": {"command": "x"}}}))
    scan = importers.scan_mcp_sources(home=home, env={}, platform_name="linux")
    cid = scan["candidates"][0]["id"]
    pm = _FakePM(fail={"bad"})
    res = importers.import_mcp_candidates(scan["_full"], [cid], pm)
    assert res["failed"] == 1
    assert res["items"][0]["error"] == "boom"


def test_import_skill_candidates_copy_and_link(tmp_path):
    home = tmp_path / "home"
    skills_root = tmp_path / "skills"
    _write(
        home / ".claude" / "skills" / "foo" / "SKILL.md",
        "---\nname: foo\ndescription: d\n---\nbody",
    )
    _write(
        home / ".claude" / "skills" / "bar.md",
        "---\nname: bar\ndescription: b\n---\nbody",
    )
    scan = importers.scan_skill_sources(home=home)
    ids = [c["id"] for c in scan["candidates"]]

    res = importers.import_skill_candidates(scan["_full"], ids, mode="copy", skills_root=skills_root)
    assert (res["imported"], res["skipped"], res["failed"]) == (2, 0, 0)
    assert (skills_root / "foo" / "SKILL.md").is_file()
    assert (skills_root / "bar" / "SKILL.md").is_file()

    # 重复导入 → 跳过
    again = importers.import_skill_candidates(scan["_full"], ids, mode="copy", skills_root=skills_root)
    assert again["skipped"] == 2

    # link 模式
    link_root = tmp_path / "skills_link"
    scan2 = importers.scan_skill_sources(home=home)
    ids2 = [c["id"] for c in scan2["candidates"]]
    res2 = importers.import_skill_candidates(scan2["_full"], ids2, mode="link", skills_root=link_root)
    assert res2["imported"] == 2
    assert (link_root / "foo").is_symlink()
    assert (link_root / "bar" / "SKILL.md").is_symlink()


# ──────────────────────── page 集成 ────────────────────────


def test_import_payload_and_apply_roundtrip(qtbot, monkeypatch):
    page = import_module("plugins.capability-manager.ui.page")
    monkeypatch.setattr(page.CapabilityPage, "_create_view", lambda self: setattr(self, "_view", None))
    monkeypatch.setattr(page.CapabilityPage, "load", lambda self: None)
    host = MagicMock()
    with patch("app.core.services.plugin_host_service.PluginHostService.get_instance", return_value=host):
        panel = page.CapabilityPage()
    qtbot.addWidget(panel)
    pm = MagicMock()
    pm.is_initialized.return_value = True
    pm.get_mcp_servers.return_value = []
    panel._plugin_manager = lambda: pm

    scanned = {
        "sources": [{"kind": "k", "label": "K", "path": "p", "exists": True, "count": 1, "error": ""}],
        "candidates": [
            {
                "id": "c1",
                "name": "fs",
                "source": "k",
                "source_label": "K",
                "transport": "stdio",
                "detail": "npx",
                "meta": "",
                "warnings": [],
                "disabled": False,
                "exists": False,
            }
        ],
        "_full": {
            "c1": {
                "id": "c1",
                "name": "fs",
                "source": "k",
                "transport": "stdio",
                "disabled": False,
                "command": "npx",
                "args": [],
                "env": {},
                "url": "",
                "headers": {},
                "enabled": True,
            }
        },
    }
    monkeypatch.setattr(page, "scan_mcp_sources", lambda **kw: {**scanned, "_full": dict(scanned["_full"])})
    applied = []

    def _fake_apply(full, ids, pm_):
        applied.append((ids, pm_))
        return {"imported": 1, "skipped": 0, "failed": 0, "items": [{"name": "fs", "status": "imported", "error": ""}]}

    monkeypatch.setattr(page, "import_mcp_candidates", _fake_apply)

    payload = panel.detail_payload("import", "mcp")
    assert payload["token"].startswith("mcp-")
    assert payload["candidates"][0]["name"] == "fs"

    panel.run_action(f"import:apply:{payload['token']}:copy:c1")
    assert applied and applied[0][0] == ["c1"]
    assert panel.detail_payload("import", "last")["imported"] == 1
    # token 一次性：重复提交返回过期提示
    panel.run_action(f"import:apply:{payload['token']}:copy:c1")
    assert panel.detail_payload("import", "last")["failed"] == 1

    panel._reload.stop()
    panel.deleteLater()
