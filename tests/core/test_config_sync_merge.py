# -*- coding: utf-8 -*-
"""云同步 LWW 合并与内容指纹测试。

覆盖三条核心约束：
1. 内容没变 → 零网络请求，不产生空 commit；
2. 远端被别的设备改过 → 先合并，绝不覆盖；
3. 冲突 → 本地优先 + 远端副本留档，双方内容都不丢。

合并算法细节见 tests/core/test_sync_lww.py 与 tests/core/test_sync_meta_recorder.py。

Run: pytest tests/core/test_config_sync_merge.py -v
"""

import base64
import json
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from plugins.integrations.sync import fingerprint as fp


# =============================================================================
# 1. 内容指纹与确定性打包
# =============================================================================


class TestFingerprint:
    def test_dir_fingerprint_ignores_mtime(self, tmp_path):
        """内容相同、mtime 不同 → 指纹相同（watchfiles 的 touch 不应触发上传）"""
        d = tmp_path / "d"
        d.mkdir()
        (d / "a.txt").write_text("hello", encoding="utf-8")
        first = fp.dir_fingerprint(d)

        time.sleep(0.01)
        (d / "a.txt").write_text("hello", encoding="utf-8")
        assert fp.dir_fingerprint(d) == first

    def test_dir_fingerprint_changes_with_content(self, tmp_path):
        d = tmp_path / "d"
        d.mkdir()
        f = d / "a.txt"
        f.write_text("v1", encoding="utf-8")
        first = fp.dir_fingerprint(d)
        f.write_text("v2", encoding="utf-8")
        assert fp.dir_fingerprint(d) != first

    def test_excludes_runtime_junk(self, tmp_path):
        """__pycache__ / .DS_Store / *.pyc 不进清单，也不会污染跨平台同步"""
        d = tmp_path / "d"
        (d / "__pycache__").mkdir(parents=True)
        (d / "keep.txt").write_text("x", encoding="utf-8")
        (d / "__pycache__" / "m.cpython-314.pyc").write_bytes(b"junk")
        (d / ".DS_Store").write_bytes(b"junk")
        (d / "debug.log").write_text("junk", encoding="utf-8")
        manifest = fp.dir_manifest(d)
        assert list(manifest) == ["keep.txt"]

    def test_stable_zip_is_deterministic(self, tmp_path):
        """同内容两次打包字节完全一致（否则 zip 哈希永远判「变了」）"""
        d = tmp_path / "d"
        d.mkdir()
        (d / "a.txt").write_text("hello", encoding="utf-8")
        (d / "sub").mkdir()
        (d / "sub" / "b.txt").write_text("world", encoding="utf-8")
        z1 = fp.build_stable_zip(d)
        time.sleep(0.01)
        (d / "a.txt").write_text("hello", encoding="utf-8")
        z2 = fp.build_stable_zip(d)
        assert z1 == z2
        assert fp.git_blob_sha(z1) == fp.git_blob_sha(z2)

    def test_git_blob_sha_matches_git(self, tmp_path):
        """git_blob_sha 必须与 git hash-object 一致（远端 sha 才能直接比对）"""
        data = b"drifox sync probe\n"
        expected = (
            subprocess.run(
                ["git", "hash-object", "--stdin"],
                input=data,
                capture_output=True,
                check=True,
            )
            .stdout.decode()
            .strip()
        )
        assert fp.git_blob_sha(data) == expected


# =============================================================================
# 4. ConfigSyncService 上传链路
# =============================================================================


def _resp(status=200, json_data=None):
    m = MagicMock()
    m.status_code = status
    m.json.return_value = json_data if json_data is not None else {}
    m.text = json.dumps(json_data or {})
    return m


@pytest.fixture
def svc(tmp_path, monkeypatch):
    """隔离到 tmp_path 的服务实例（真实文件系统，不用 MagicMock 路径）"""
    from plugins.integrations.sync import config_sync as cs

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    service = cs.ConfigSyncService.get_instance()
    service._state = "idle"
    service._drive = MagicMock()
    service._drive.put.return_value = True, "new_sha"
    service._owner = "owner"
    service._initial_sync_completed = True
    service._config_remote_sha = None
    service._custom_remote_sha = None
    service._ext_remote_sha = {}
    service._ext_dirty = {}
    service._content_hashes = {}
    service._merge_bases = set()
    service._meta_recorder = None  # 隔离单例记账器，防跨用例 session_touched 污染
    service._upload_lock = threading.Lock()
    service._sync_base_dir = tmp_path / "cache" / "sync_base"
    service._sha_cache_path = tmp_path / ".sync_shas.json"
    service._device_tag = "testbox-abcd"
    service._suppress_until = 0.0
    service._config_path = tmp_path / "app.config"
    service._user_custom_path = tmp_path / "plugins" / "user-custom"
    service._user_custom_path.mkdir(parents=True, exist_ok=True)
    yield service
    # 谁污染谁清理：_apply_config_merge 会置 Settings 写盘保护（60s 兜底
    # QTimer 在测试进程内不触发），残留会让后续用例的 cfg.save() 静默不落盘
    service._meta_recorder = None
    try:
        from plugins.foundation.utils.config import Settings

        Settings.get_instance()._suppress_save_reason = None
    except Exception:
        pass
    service._state = "disabled"


def _zip_b64(root: Path, prefix: str = "") -> str:
    return base64.b64encode(fp.build_stable_zip(root, arc_prefix=prefix)).decode("utf-8")


class TestUploadUnit:
    def test_unchanged_content_makes_no_request(self, svc):
        """内容指纹未变 → 不打包、不发请求（空上传根治）

        先落一份条目表模拟「已完成升级迁移」；没有条目表时会被强制上传一次
        （见 test_dir_without_meta_forces_migration_upload）。
        """
        (svc._user_custom_path / "x.txt").write_text("v1", encoding="utf-8")
        svc._save_dir_meta("user-custom", {}, 0)
        svc._content_hashes["user-custom"] = fp.dir_fingerprint(svc._user_custom_path)
        client = MagicMock()

        ok = svc._upload_unit("user-custom", "drifox/user-custom.zip", svc._user_custom_path, client)

        assert ok is True
        assert client.put.call_count == 0
        assert client.post.call_count == 0
        assert client.get.call_count == 0

    def test_clean_version_skips_write(self, svc):
        svc._config_path.write_text('{"UI": {}}', encoding="utf-8")
        svc._config_remote_sha = "opaque-etag"
        svc._content_hashes["app.config"] = svc._unit_content_hash("app.config", svc._config_path)
        assert svc._upload_unit("app.config", "remote", svc._config_path, MagicMock())
        svc._drive.put.assert_not_called()

    def test_dir_without_meta_forces_migration_upload(self, svc):
        """目录还没有条目表（旧版本升级上来）→ 即使内容指纹未变也要传一次带元数据的包

        否则云端 zip 永远缺 .__drifox_sync__.json，目录删除只能退化成 union。
        """
        (svc._user_custom_path / "x.txt").write_text("v1", encoding="utf-8")
        svc._content_hashes["user-custom"] = fp.dir_fingerprint(svc._user_custom_path)
        svc._custom_remote_sha = "old_sha"
        assert not svc._dir_meta_path("user-custom").exists()

        client = MagicMock()
        svc._drive.stat.return_value = "old_sha"

        assert svc._upload_unit("user-custom", "drifox/user-custom.zip", svc._user_custom_path, client) is True
        assert len([c for c in svc._drive.put.call_args_list if "/conflicts/" not in c.args[0]]) == 1
        assert svc._dir_meta_path("user-custom").exists()

    def test_diverged_remote_is_merged_not_overwritten(self, svc, tmp_path):
        """远端被别的设备改过 → 先合并，冲突保留本地并生成远端副本"""
        svc._custom_remote_sha = "base_sha"

        # 本地：a.txt 改成 local（未上传）
        (svc._user_custom_path / "a.txt").write_text("local", encoding="utf-8")

        # 远端：a.txt 改成 remote，另有 b.txt
        remote_dir = tmp_path / "remote_src"
        remote_dir.mkdir()
        (remote_dir / "a.txt").write_text("remote", encoding="utf-8")
        (remote_dir / "b.txt").write_text("from-other-device", encoding="utf-8")
        remote_b64 = _zip_b64(remote_dir)

        client = MagicMock()
        svc._drive.stat.return_value = "live_sha"
        svc._drive.read.return_value = base64.b64decode(remote_b64), "live_sha"

        ok = svc._upload_unit("user-custom", "drifox/user-custom.zip", svc._user_custom_path, client)

        assert ok is True
        # 本地内容不丢
        assert (svc._user_custom_path / "a.txt").read_text(encoding="utf-8") == "local"
        # 远端独有文件被补入
        assert (svc._user_custom_path / "b.txt").read_text(encoding="utf-8") == "from-other-device"
        # 冲突：对方版本留档到业务目录之外（插件不会扫描到）
        assert not [p for p in svc._user_custom_path.iterdir() if "remote-" in p.name]
        archived = list((tmp_path / "conflicts").rglob("a.txt"))
        assert len(archived) == 1
        assert archived[0].read_text(encoding="utf-8") == "remote"
        # 合并后确实发起了写入（把合并结果推回云端）
        assert len([c for c in svc._drive.put.call_args_list if "/conflicts/" not in c.args[0]]) == 1

    def test_conflict_archived_outside_business_dir(self, svc, tmp_path):
        """冲突副本不落业务目录（插件会误读），改落 conflicts/ 并推到远端独立目录"""
        svc._custom_remote_sha = "base_sha"
        (svc._user_custom_path / "a.txt").write_text("local", encoding="utf-8")

        remote_dir = tmp_path / "remote2"
        remote_dir.mkdir()
        (remote_dir / "a.txt").write_text("remote", encoding="utf-8")
        client = MagicMock()
        svc._drive.stat.return_value = "live_sha"
        svc._drive.read.return_value = base64.b64decode(_zip_b64(remote_dir)), "live_sha"

        assert svc._upload_unit("user-custom", "drifox/user-custom.zip", svc._user_custom_path, client) is True

        # 业务目录只有主文件，没有任何副本
        assert sorted(p.name for p in svc._user_custom_path.iterdir()) == ["a.txt"]
        # 本地留档在 conflicts/
        assert list((tmp_path / "conflicts").rglob("a.txt"))
        # 远端也收到一份归档，路径在业务 zip 之外（新路径走 POST 新建）
        urls = [c.args[0] for c in svc._drive.put.call_args_list if c.args]
        assert any("drifox/conflicts/" in u for u in urls)

    def test_no_base_still_merges_instead_of_overwrite(self, svc, tmp_path):
        """没有 base（新机器 / sha 缓存被清）且远端已有内容 → 必须合并，不能直接覆盖"""
        (svc._user_custom_path / "mine.txt").write_text("local-only", encoding="utf-8")
        remote_dir = tmp_path / "r3"
        remote_dir.mkdir()
        (remote_dir / "theirs.txt").write_text("cloud-only", encoding="utf-8")
        client = MagicMock()
        svc._drive.stat.return_value = "live_sha"
        svc._drive.read.return_value = base64.b64decode(_zip_b64(remote_dir)), "live_sha"

        ok = svc._upload_unit("user-custom", "drifox/user-custom.zip", svc._user_custom_path, client)

        assert ok is True
        assert (svc._user_custom_path / "mine.txt").read_text(encoding="utf-8") == "local-only"
        assert (svc._user_custom_path / "theirs.txt").read_text(encoding="utf-8") == "cloud-only"

    def test_upload_without_base_is_remote_authoritative(self, svc):
        """无合并基准（解绑重绑）上传前合并以云端为权威，本地旧配置不覆盖远端"""
        local = {
            "UI": {"FontSize": "12"},
            "System": {
                "SyncMeta": json.dumps(
                    {"version": 1, "clock": 99, "entries": {"UI.FontSize": {"h": "a", "t": 99}}}
                )
            },
        }
        remote = {
            "UI": {"FontSize": "18"},
            "System": {
                "SyncMeta": json.dumps(
                    {"version": 1, "clock": 7, "entries": {"UI.FontSize": {"h": "b", "t": 7}}}
                )
            },
        }
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")
        remote_b64 = base64.b64encode(json.dumps(remote).encode("utf-8")).decode("utf-8")

        client = MagicMock()
        svc._drive.stat.return_value = "live_sha"
        svc._drive.read.return_value = base64.b64decode(remote_b64), "live_sha"

        assert svc._upload_unit("app.config", "drifox/app.config", svc._config_path, client) is True

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["UI"]["FontSize"] == "18"
        assert len([c for c in svc._drive.put.call_args_list if "/conflicts/" not in c.args[0]]) == 1

    def test_put_conflict_does_not_retry_overwrite(self, svc, share_file_provider):
        """PUT 报 sha 冲突时不重试覆盖：必须放弃本次写入，等下一轮合并"""
        path = share_file_provider.path(svc._config_path.parent)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[]", encoding="utf-8")
        svc._ext_remote_sha["file:share_records"] = "base_sha"
        client = MagicMock()
        svc._drive.stat.return_value = "base_sha"
        svc._drive.put.return_value = False, None

        ok = svc._upload_unit("ext:file:share_records", "drifox/share_records.json", path, client)

        assert ok is False
        # 只发了一次 PUT，没有「拉最新 sha 再覆盖」的第二次写
        assert len([c for c in svc._drive.put.call_args_list if "/conflicts/" not in c.args[0]]) == 1

    def test_provider_not_pushed_with_config_change(self, svc):
        """app.config 变脏不再搭车推送 provider（1.6MB 空转的根因）"""
        from plugins.integrations.sync import config_sync as cs

        provider_dir = svc._user_custom_path.parent / "assistant_hub"
        provider_dir.mkdir(parents=True, exist_ok=True)
        (provider_dir / "m.md").write_text("note", encoding="utf-8")
        provider = cs.SyncContentProvider(
            provider_id="assistant_hub",
            label="助手",
            local_dir=str(provider_dir),
            remote_path="drifox/ext/assistant_hub.zip",
        )
        cs._sync_content_providers["assistant_hub"] = provider
        try:
            svc._config_path.write_text(json.dumps({"UI": {}}), encoding="utf-8")
            svc._config_dirty = True
            svc._ext_dirty = {}
            with patch.object(svc, "_drive", MagicMock()):
                with patch.object(svc, "_upload_unit", return_value=True) as mock_unit:
                    svc._do_upload()
            called_units = [c[0][0] for c in mock_unit.call_args_list]
            assert "app.config" in called_units
            assert "ext:assistant_hub" not in called_units
        finally:
            cs._sync_content_providers.pop("assistant_hub", None)


class TestConfigMergeLww:
    """app.config 的 LWW 合并（用户报障：删掉的服务商同步后复活）"""

    def test_oauth_new_login_keeps_local_record_and_replaces_tombstone(self, svc):
        profile = {"provider_name": "OpenAI Codex (OAuth)", "API_URL": "https://example.test"}
        old = {**profile, "config_id": "old", "API_KEY": "seed-a"}
        new = {**profile, "config_id": "new", "API_KEY": "seed-b"}
        key = "LLM.SavedProviders.old"
        local = {"LLM": {"SavedProviders": {"old": old}}}
        meta = {"version": 1, "clock": 20, "entries": {key: {"h": "h", "t": 20, "d": True}}}
        remote = {"LLM": {"SavedProviders": {"new": new}}, "System": {"SyncMeta": json.dumps(meta)}}
        svc._save_base_config(local)
        svc._config_path.write_bytes(json.dumps(local).encode())
        for _ in range(2):
            svc._apply_config_merge(json.dumps(remote).encode())
            data = json.loads(svc._config_path.read_bytes())
            assert data["LLM"]["SavedProviders"] == {"old": old, "new": new}
            record = json.loads(data["System"]["SyncMeta"])["entries"][key]
            assert not record.get("d") and record["t"] > 20

    def test_remote_provider_delete_propagates(self, svc):
        local_meta = {
            "version": 1,
            "clock": 3,
            "entries": {
                "LLM.SavedProviders.p1": {"h": "h1", "t": 2},
                "LLM.SavedProviders.p2": {"h": "h2", "t": 2},
            },
        }
        remote_meta = {
            "version": 1,
            "clock": 9,
            "entries": {
                "LLM.SavedProviders.p1": {"h": "h1", "t": 2},
                "LLM.SavedProviders.p2": {"h": "h2", "t": 9, "d": True},
            },
        }
        local = {
            "LLM": {"SavedProviders": {"p1": {"name": "a"}, "p2": {"name": "b"}}},
            "System": {"SyncMeta": json.dumps(local_meta)},
        }
        remote = {
            "LLM": {"SavedProviders": {"p1": {"name": "a"}}},
            "System": {"SyncMeta": json.dumps(remote_meta)},
        }
        svc._save_base_config(local)
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert set(data["LLM"]["SavedProviders"]) == {"p1"}
        state = json.loads(data["System"]["SyncMeta"])
        assert state["entries"]["LLM.SavedProviders.p2"]["d"] is True
        assert int(state["clock"]) >= 9

    def test_remote_newer_value_taken(self, svc):
        local = {
            "UI": {"FontSize": "12"},
            "System": {
                "SyncMeta": json.dumps(
                    {"version": 1, "clock": 2, "entries": {"UI.FontSize": {"h": "a", "t": 2}}}
                )
            },
        }
        remote = {
            "UI": {"FontSize": "18"},
            "System": {
                "SyncMeta": json.dumps(
                    {"version": 1, "clock": 7, "entries": {"UI.FontSize": {"h": "b", "t": 7}}}
                )
            },
        }
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["UI"]["FontSize"] == "18"

    def test_without_meta_keeps_local_and_archives_remote(self, svc):
        """两端都没有 SyncMeta（老版本抹掉）→ 本地优先，远端值进备份留档"""
        local = {"UI": {"FontSize": "12"}}
        remote = {"UI": {"FontSize": "18"}}
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["UI"]["FontSize"] == "12"
        assert "SyncMeta" in data["System"]

    def test_remote_authority_ignores_local_higher_ts(self, svc):
        """无合并基准时云端权威：本地旧快照的 t 再大也不能覆盖云端（解绑重绑事故）"""
        local = {
            "UI": {"FontSize": "12"},
            "System": {
                "SyncMeta": json.dumps(
                    {"version": 1, "clock": 99, "entries": {"UI.FontSize": {"h": "a", "t": 99}}}
                )
            },
        }
        remote = {
            "UI": {"FontSize": "18"},
            "System": {
                "SyncMeta": json.dumps(
                    {"version": 1, "clock": 7, "entries": {"UI.FontSize": {"h": "b", "t": 7}}}
                )
            },
        }
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"), remote_authority=True)

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["UI"]["FontSize"] == "18"
        state = json.loads(data["System"]["SyncMeta"])
        assert state["entries"]["UI.FontSize"] == {"h": "b", "t": 7}

    def test_remote_authority_lifts_zero_ts(self, svc):
        """云端权威合并后本地独有键必须拿到正时间戳，留 t=0 会让两端平局各自为政"""
        local = {"UI": {"FontSize": "12", "OnlyLocal": 1}}
        remote = {"UI": {"FontSize": "18"}}
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"), remote_authority=True)

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        entries = json.loads(data["System"]["SyncMeta"])["entries"]
        assert entries["UI.OnlyLocal"]["t"] > 0
        assert entries["UI.FontSize"]["t"] > 0

    def test_download_without_base_is_remote_authoritative(self, svc):
        """没有合并基准（解绑重绑）→ 下载合并以云端为权威，本地旧值不赢"""
        local = {
            "UI": {"FontSize": "12"},
            "System": {
                "SyncMeta": json.dumps(
                    {"version": 1, "clock": 99, "entries": {"UI.FontSize": {"h": "a", "t": 99}}}
                )
            },
        }
        remote = {
            "UI": {"FontSize": "18"},
            "System": {
                "SyncMeta": json.dumps(
                    {"version": 1, "clock": 7, "entries": {"UI.FontSize": {"h": "b", "t": 7}}}
                )
            },
        }
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")
        svc._config_remote_sha = None

        with patch.object(
            svc, "_read_remote_bytes", return_value=(json.dumps(remote).encode("utf-8"), "cloud_sha")
        ):
            assert svc._download_config_merge() is True

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["UI"]["FontSize"] == "18"


class TestDirMergeThreeWay:
    """目录合并三方判定回归（2026-11-02 全局 MEMORY.md 跨设备丢失）。

    两台设备 Lamport clock 各自独立推进，clock 高的设备旧内容 t 永远大于
    clock 低的设备新内容 t，纯 t 比较会静默丢弃远端更新且不留档。
    判定改三方：base = 双方条目表 h，本地没改 + 远端改了 → 采纳远端。
    """

    def test_adopts_remote_change_when_local_untouched_even_if_local_t_higher(self, svc, tmp_path):
        """本地没改（内容==base）+ 远端改了（t 更低）→ 必须采纳远端"""
        from plugins.integrations.sync.lww import dir_meta_payload

        f = svc._user_custom_path / "MEMORY.md"
        f.write_text("old-5590", encoding="utf-8")
        h_old = fp.file_fingerprint(f)
        # 本地条目表：base=h_old，t=809（clock 高设备的旧内容）
        svc._save_dir_meta("user-custom", {"MEMORY.md": {"h": h_old, "t": 809}}, 809)

        remote_dir = tmp_path / "rnew"
        remote_dir.mkdir()
        (remote_dir / "MEMORY.md").write_text("new-7728", encoding="utf-8")
        meta = dir_meta_payload(
            {"MEMORY.md": {"h": fp.file_fingerprint(remote_dir / "MEMORY.md"), "t": 698}},
            698,
        )
        zip_bytes = fp.build_stable_zip(remote_dir, sync_meta=meta)
        with patch.object(svc, "_read_remote_bytes", return_value=(zip_bytes, "sha3w1")):
            assert svc._download_user_custom_merge() is True

        assert f.read_text(encoding="utf-8") == "new-7728"
        saved = svc._load_dir_meta("user-custom").get("entries") or {}
        assert saved.get("MEMORY.md", {}).get("h") == fp.file_fingerprint(f)

    def test_local_edit_wins_and_remote_archived_when_both_changed(self, svc, tmp_path):
        """本地改了 + 远端也改了（真冲突）→ 本地优先 + 远端留档"""
        from plugins.integrations.sync.lww import dir_meta_payload

        f = svc._user_custom_path / "doc.md"
        f.write_text("base", encoding="utf-8")
        h_base = fp.file_fingerprint(f)
        f.write_text("local-edit", encoding="utf-8")
        # 本地条目表还停在 base → 本地改了
        svc._save_dir_meta("user-custom", {"doc.md": {"h": h_base, "t": 10}}, 10)

        remote_dir = tmp_path / "rboth"
        remote_dir.mkdir()
        (remote_dir / "doc.md").write_text("remote-edit", encoding="utf-8")
        meta = dir_meta_payload(
            {"doc.md": {"h": h_base, "t": 5}},  # 远端 base 也是 base → 远端也改了
            5,
        )
        zip_bytes = fp.build_stable_zip(remote_dir, sync_meta=meta)
        with patch.object(svc, "_read_remote_bytes", return_value=(zip_bytes, "sha3w2")):
            assert svc._download_user_custom_merge() is True

        assert f.read_text(encoding="utf-8") == "local-edit"
        # 远端版本留档（conflicts 目录），不静默丢
        conflicts_root = Path(svc._sync_base_dir).parent.parent / "conflicts"
        archived = list(conflicts_root.rglob("doc.md"))
        assert archived, "真冲突时远端副本必须留档"

    def test_follows_remote_delete_when_local_untouched(self, svc, tmp_path):
        """本地没改 + 远端墓碑 → 跟随删除（不看 t）"""
        from plugins.integrations.sync.lww import dir_meta_payload

        f = svc._user_custom_path / "gone.md"
        f.write_text("same", encoding="utf-8")
        h = fp.file_fingerprint(f)
        svc._save_dir_meta("user-custom", {"gone.md": {"h": h, "t": 900}}, 900)

        remote_dir = tmp_path / "rdel3w"
        remote_dir.mkdir()
        meta = dir_meta_payload({"gone.md": {"h": h, "t": 100, "d": True}}, 100)
        zip_bytes = fp.build_stable_zip(remote_dir, sync_meta=meta)
        with patch.object(svc, "_read_remote_bytes", return_value=(zip_bytes, "sha3w3")):
            assert svc._download_user_custom_merge() is True

        assert not f.exists()

    def test_remote_edit_wins_over_local_delete_only_if_remote_changed(self, svc, tmp_path):
        """本地删了 + 远端改了 → 冲突：保删除 + 远端留档（不静默二选一丢数据）"""
        from plugins.integrations.sync.lww import dir_meta_payload

        h_base = "b" * 64
        # 本地：文件已删，条目表墓碑 t 高
        svc._save_dir_meta("user-custom", {"doc.md": {"h": h_base, "t": 900, "d": True}}, 900)

        remote_dir = tmp_path / "rdelvs"
        remote_dir.mkdir()
        (remote_dir / "doc.md").write_text("remote-edit", encoding="utf-8")
        meta = dir_meta_payload({"doc.md": {"h": h_base, "t": 100}}, 100)
        zip_bytes = fp.build_stable_zip(remote_dir, sync_meta=meta)
        with patch.object(svc, "_read_remote_bytes", return_value=(zip_bytes, "sha3w4")):
            assert svc._download_user_custom_merge() is True

        assert not (svc._user_custom_path / "doc.md").exists()
        conflicts_root = Path(svc._sync_base_dir).parent.parent / "conflicts"
        archived = list(conflicts_root.rglob("doc.md"))
        assert archived, "删除与修改冲突时远端副本必须留档"


class TestDownloadMerge:
    def test_download_merge_keeps_local_only_files(self, svc, tmp_path):
        """下载不整包覆盖：本地独有文件与本地改动都保留"""
        # 本地：a.txt 改过 + 独有 mine.txt
        (svc._user_custom_path / "a.txt").write_text("local-edit", encoding="utf-8")
        (svc._user_custom_path / "mine.txt").write_text("only-here", encoding="utf-8")

        # 远端：a.txt 未改，新增 remote.txt
        remote_dir = tmp_path / "r"
        remote_dir.mkdir()
        (remote_dir / "a.txt").write_text("old", encoding="utf-8")
        (remote_dir / "remote.txt").write_text("from-cloud", encoding="utf-8")

        with patch.object(
            svc,
            "_read_remote_bytes",
            return_value=(fp.build_stable_zip(remote_dir), "cloud_sha"),
        ):
            assert svc._download_user_custom_merge() is True

        assert (svc._user_custom_path / "a.txt").read_text(encoding="utf-8") == "local-edit"
        assert (svc._user_custom_path / "mine.txt").read_text(encoding="utf-8") == "only-here"
        assert (svc._user_custom_path / "remote.txt").read_text(encoding="utf-8") == "from-cloud"

    def test_download_merge_records_base_content_hash(self, svc, tmp_path):
        """合并后 content_hash 记录「远端那份内容」的指纹，本地独有改动仍会被上传"""
        remote_dir = tmp_path / "r2"
        remote_dir.mkdir()
        (remote_dir / "a.txt").write_text("cloud", encoding="utf-8")
        zip_bytes = fp.build_stable_zip(remote_dir)
        with patch.object(svc, "_read_remote_bytes", return_value=(zip_bytes, "cloud_sha")):
            svc._download_user_custom_merge()
        assert svc._content_hashes["user-custom"] == fp.manifest_digest(fp.dir_manifest(remote_dir))
        # 本地独有文件存在 → 指纹与基准不同 → 会被判定为有未同步改动
        (svc._user_custom_path / "local.txt").write_text("x", encoding="utf-8")
        assert "user-custom" in set(svc._pending_units())

    def test_dir_remote_tombstone_deletes_local_file(self, svc, tmp_path):
        """远端墓碑 t 更大 → 本地文件被删（换机后删除也能传播）"""
        from plugins.integrations.sync.lww import dir_meta_payload

        local_a = svc._user_custom_path / "a.txt"
        local_b = svc._user_custom_path / "b.txt"
        local_a.write_text("a", encoding="utf-8")
        local_b.write_text("b", encoding="utf-8")
        h_a = fp.file_fingerprint(local_a)
        h_b = fp.file_fingerprint(local_b)
        svc._save_dir_meta(
            "user-custom",
            {"a.txt": {"h": h_a, "t": 1}, "b.txt": {"h": h_b, "t": 1}},
            1,
        )

        remote_dir = tmp_path / "rdel"
        remote_dir.mkdir()
        (remote_dir / "a.txt").write_text("a", encoding="utf-8")
        meta = dir_meta_payload(
            {"a.txt": {"h": h_a, "t": 1}, "b.txt": {"h": h_b, "t": 9, "d": True}},
            9,
        )
        zip_bytes = fp.build_stable_zip(remote_dir, sync_meta=meta)
        with patch.object(svc, "_read_remote_bytes", return_value=(zip_bytes, "sha2")):
            assert svc._download_user_custom_merge() is True

        assert local_a.exists()
        assert not local_b.exists()

    def test_dir_meta_entry_not_extracted(self, svc, tmp_path):
        """包内元数据条目只用于合并，绝不落到用户目录（会被插件扫描）"""
        remote_dir = tmp_path / "rmeta"
        remote_dir.mkdir()
        (remote_dir / "a.txt").write_text("a", encoding="utf-8")
        zip_bytes = fp.build_stable_zip(remote_dir, sync_meta='{"version":1,"clock":1,"entries":{}}')
        with patch.object(svc, "_read_remote_bytes", return_value=(zip_bytes, "sha3")):
            svc._download_user_custom_merge()
        assert not (svc._user_custom_path / ".__drifox_sync__.json").exists()
        assert (svc._user_custom_path / "a.txt").exists()

    def test_dir_local_delete_not_resurrected(self, svc, tmp_path):
        """本地删了文件并写墓碑，远端仍是旧版 → 不复活"""
        from plugins.integrations.sync.lww import dir_meta_payload

        h_a = "0" * 64
        svc._save_dir_meta(
            "user-custom",
            {"a.txt": {"h": h_a, "t": 5, "d": True}},
            5,
        )

        remote_dir = tmp_path / "rres"
        remote_dir.mkdir()
        (remote_dir / "a.txt").write_text("old", encoding="utf-8")
        meta = dir_meta_payload({"a.txt": {"h": fp.file_fingerprint(remote_dir / "a.txt"), "t": 1}}, 1)
        zip_bytes = fp.build_stable_zip(remote_dir, sync_meta=meta)
        with patch.object(svc, "_read_remote_bytes", return_value=(zip_bytes, "sha4")):
            assert svc._download_user_custom_merge() is True

        assert not (svc._user_custom_path / "a.txt").exists()

    def test_dir_empty_meta_follows_remote_tombstone(self, svc, tmp_path):
        """本地无条目表（重绑/清缓存/首次升级）+ 远端已删 → 跟随删除

        回归：空表时 reconcile 曾把本地现存文件打成高于墓碑的 live t，
        墓碑在 LWW 中必输，对端删除永远不传播（2026-10-31 user-custom
        commands 删除未同步）。本地独有且远端无记录的文件必须保留。
        """
        from plugins.integrations.sync.lww import dir_meta_payload

        cmd_dir = svc._user_custom_path / "commands"
        cmd_dir.mkdir()
        (cmd_dir / "team.md").write_text("cmd", encoding="utf-8")
        (svc._user_custom_path / "mine.txt").write_text("local only", encoding="utf-8")

        # 远端：commands/team.md 已被删除端删掉（墓碑），mine.txt 仍在
        remote_dir = tmp_path / "rtomb"
        remote_dir.mkdir()
        (remote_dir / "mine.txt").write_text("local only", encoding="utf-8")
        meta = dir_meta_payload(
            {
                "mine.txt": {"h": fp.file_fingerprint(remote_dir / "mine.txt"), "t": 1},
                "commands/team.md": {"h": "a" * 64, "t": 3, "d": True},
            },
            3,
        )
        zip_bytes = fp.build_stable_zip(remote_dir, sync_meta=meta)
        with patch.object(svc, "_read_remote_bytes", return_value=(zip_bytes, "sha5")):
            assert svc._download_user_custom_merge() is True

        assert not (svc._user_custom_path / "commands" / "team.md").exists()
        assert (svc._user_custom_path / "mine.txt").exists()
        # 墓碑必须进本地条目表持久化，否则下次上传会把它反杀回云端
        saved = svc._load_dir_meta("user-custom").get("entries") or {}
        assert saved.get("commands/team.md", {}).get("d") is True


class TestOutOfBandEdit:
    """带外编辑值三方判定（2026-11-16 网页改主题被启动合并覆盖回推）。

    用户在 云端改 app.config：只改值、不 bump t/h、clock 甚至倒退
    （网页底稿是旧版本）。纯 LWW 下这种改动必败；值三方判定（base 业务
    配置副本）让「只有远端动了值」的条目直接采纳远端。
    """

    BASE_NAME = "app.config.base.json"

    @staticmethod
    def _cfg(value: str, h: str, t: int) -> dict:
        return {
            "UI": {"ThemeMode": value},
            "System": {
                "SyncMeta": json.dumps(
                    {"version": 1, "clock": t, "entries": {"UI.ThemeMode": {"h": h, "t": t}}}
                )
            },
        }

    def _prepare_base(self, svc, base_cfg: dict) -> None:
        svc._sync_base_dir.mkdir(parents=True, exist_ok=True)
        (svc._sync_base_dir / self.BASE_NAME).write_text(
            json.dumps(base_cfg, ensure_ascii=False), encoding="utf-8"
        )

    def test_web_edit_wins_when_local_untouched(self, svc):
        """本地未动 + 远端带外改值（t/h 不变）→ 远端赢（旧行为：本地优先吃掉网页改动）"""
        self._prepare_base(svc, {"UI": {"ThemeMode": "light"}})
        # 本地：与 base 一致（light）；远端：网页改成 dark，SyncMeta 原封不动
        local = self._cfg("light", "h_light", 5)
        remote = self._cfg("dark", "h_light", 5)
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["UI"]["ThemeMode"] == "dark"
        entries = json.loads(data["System"]["SyncMeta"])["entries"]
        assert entries["UI.ThemeMode"]["h"] == "h_light"

    def test_web_edit_with_stale_base_wins(self, svc):
        """网页贴旧底稿（clock 倒退）+ 本地未动 → 远端赢

        真实事故时序：base 快照 clock=13792，网页提交 clock=13745，
        本地启动合并时条目 t 平局 → 本地优先 → 网页改动被吃。
        """
        self._prepare_base(svc, {"UI": {"ThemeMode": "light"}})
        local = self._cfg("light", "h_light", 13792)
        # 网页底稿是更旧的版本：t=13662，值 dark
        remote = self._cfg("dark", "h_light", 13662)
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["UI"]["ThemeMode"] == "dark"

    def test_collection_elem_web_edit_wins(self, svc):
        """集合条目（SavedProviders）内字段带外改值：本地未动 → 远端赢"""
        self._prepare_base(
            svc,
            {"LLM": {"SavedProviders": {"p1": {"name": "a", "API_URL": "https://old"}}}},
        )
        meta = json.dumps(
            {
                "version": 1,
                "clock": 5,
                "entries": {"LLM.SavedProviders.p1": {"h": "h1", "t": 5}},
            }
        )
        local = {
            "LLM": {"SavedProviders": {"p1": {"name": "a", "API_URL": "https://old"}}},
            "System": {"SyncMeta": meta},
        }
        remote = {
            "LLM": {"SavedProviders": {"p1": {"name": "a", "API_URL": "https://new"}}},
            "System": {"SyncMeta": meta},
        }
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["LLM"]["SavedProviders"]["p1"]["API_URL"] == "https://new"

    def test_local_change_still_wins(self, svc):
        """远端未动 + 本地改值 → 本地赢（三方判定不得误伤正常本地改动）"""
        self._prepare_base(svc, {"UI": {"ThemeMode": "light"}})
        local = self._cfg("dark", "h_old", 5)  # 本地改成 dark（值变了）
        remote = self._cfg("light", "h_old", 5)  # 远端还是 base 内容
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["UI"]["ThemeMode"] == "dark"

    def test_both_changed_falls_back_to_lww(self, svc):
        """双侧都改了 → 退回 t 裁决：t 高者胜"""
        self._prepare_base(svc, {"UI": {"ThemeMode": "base"}})
        local = self._cfg("local-val", "h_base", 9)
        remote = self._cfg("remote-val", "h_base", 6)
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["UI"]["ThemeMode"] == "local-val"

        local2 = self._cfg("local-val", "h_base", 6)
        remote2 = self._cfg("remote-val", "h_base", 9)
        svc._config_path.write_text(json.dumps(local2), encoding="utf-8")
        # 第一段合并已把 base 副本更新为远端值；重置回共同祖先再验证 t 裁决
        self._prepare_base(svc, {"UI": {"ThemeMode": "base"}})

        svc._apply_config_merge(json.dumps(remote2).encode("utf-8"))

        data2 = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data2["UI"]["ThemeMode"] == "remote-val"

    def test_no_base_keeps_current_lww(self, svc):
        """无 base 副本（升级首装/缓存丢失）→ 维持原平局本地优先行为"""
        local = self._cfg("light", "h_same", 5)
        remote = self._cfg("dark", "h_same", 5)
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["UI"]["ThemeMode"] == "light"

    def test_base_snapshot_updated_after_merge(self, svc):
        """合并后 base 业务副本更新为本次远端业务视图，作为下次判定基准"""
        self._prepare_base(svc, {"UI": {"ThemeMode": "light"}})
        local = self._cfg("light", "h_light", 5)
        remote = self._cfg("dark", "h_light", 5)
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        saved = json.loads((svc._sync_base_dir / self.BASE_NAME).read_text(encoding="utf-8"))
        assert saved["UI"]["ThemeMode"] == "dark"
        # 副本必须剔 SyncMeta（业务口径，下次值判定不受记账污染）
        assert "SyncMeta" not in (saved.get("System") or {})

    def test_tombstone_not_overridden_by_three_way(self, svc):
        """本地墓碑 vs 远端带外改值 → 墓碑不进值三方，按 t 裁决（t 高的墓碑仍删）

        防护：值三方不得压过删除意图；墓碑语义走专门特判与 t 裁决。
        """
        self._prepare_base(svc, {"UI": {"ThemeMode": "base"}})
        # 本地：条目是墓碑（t=9，显式删除）；远端：网页带外改值（t=5 不变）
        local = {
            "UI": {},
            "System": {
                "SyncMeta": json.dumps(
                    {"version": 1, "clock": 9, "entries": {"UI.ThemeMode": {"h": "h_base", "t": 9, "d": True}}}
                )
            },
        }
        remote = self._cfg("dark", "h_base", 5)
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")

        svc._apply_config_merge(json.dumps(remote).encode("utf-8"))

        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        # 墓碑 t=9 > 远端 t=5 → 删除仍生效（值三方未接管）
        entries = json.loads(data["System"]["SyncMeta"])["entries"]
        assert entries["UI.ThemeMode"].get("d") is True
        assert data["UI"] == {}

    def test_flush_sync_meta_suppresses_upload(self, svc):
        """_flush_sync_meta 写盘前必须开抑制窗，切断自激循环"""
        svc._meta_recorder = None  # 无 recorder 时安全返回
        svc._flush_sync_meta()  # 不抛异常即可

        from plugins.integrations.sync.meta_recorder import SyncMetaRecorder

        rec = SyncMetaRecorder(svc._device_tag)
        local = self._cfg("light", "h", 5)
        svc._config_path.write_text(json.dumps(local), encoding="utf-8")
        rec.attach(local, local["System"]["SyncMeta"])
        svc._meta_recorder = rec
        svc._suppress_until = 0.0

        rec._touch("UI.ThemeMode", "dark")
        svc._flush_sync_meta()

        assert time.time() < svc._suppress_until, "写盘后应处于抑制窗口内"
        data = json.loads(svc._config_path.read_text(encoding="utf-8"))
        assert data["System"]["SyncMeta"] == rec.dump(), "磁盘 SyncMeta 应与记账器一致"

    def test_business_hash_ignores_sync_meta(self, svc):
        """闸门 1 指纹剔除 SyncMeta：只有记账变化的写盘不再触发真上传"""
        svc._config_path.write_text(json.dumps(self._cfg("light", "h", 5)), encoding="utf-8")
        h1 = svc._unit_content_hash("app.config", svc._config_path)

        # 只改 SyncMeta（模拟上传前 flush 写盘）
        cfg = self._cfg("light", "h", 6)
        cfg["System"]["SyncMeta"] = json.dumps(
            {"version": 1, "clock": 6, "entries": {"UI.ThemeMode": {"h": "h", "t": 6}}}
        )
        svc._config_path.write_text(json.dumps(cfg), encoding="utf-8")
        h2 = svc._unit_content_hash("app.config", svc._config_path)
        assert h1 == h2

        # 业务值变了 → 指纹必须变
        svc._config_path.write_text(json.dumps(self._cfg("dark", "h", 6)), encoding="utf-8")
        h3 = svc._unit_content_hash("app.config", svc._config_path)
        assert h1 != h3


@pytest.fixture
def devices(tmp_path, monkeypatch):
    from plugins.integrations.sync import config_sync as cs

    cloud = {}
    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)

    def open_device(name):
        root = tmp_path / name
        root.mkdir(exist_ok=True)
        monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: root)
        service = cs.ConfigSyncService()
        service._drive = MagicMock()
        service._get_remote_file_sha = lambda path, client=None: fp.git_blob_sha(cloud[path]) if path in cloud else None
        service._read_remote_bytes = lambda path, client=None: (cloud[path], fp.git_blob_sha(cloud[path]))

        def put(payload, path, sha, client, label):
            assert sha == service._get_remote_file_sha(path)
            cloud[path] = payload
            return True, fp.git_blob_sha(payload)

        service._put_file = put
        return service

    return open_device, cloud


@pytest.mark.parametrize("unit", ["user-custom", "ext:assistant_hub"])
def test_concurrent_directory_upload_preserves_both_edits(devices, unit):
    from plugins.integrations.sync import config_sync as cs

    open_device, cloud = devices
    a, b = open_device("a"), open_device("b")
    remote = cs.USER_CUSTOM_REMOTE_PATH if unit == "user-custom" else "drifox/ext/assistant_hub.zip"
    for device in (a, b):
        device._user_custom_path.mkdir(parents=True)
    a_file = a._user_custom_path / "MEMORY.md"
    b_file = b._user_custom_path / "MEMORY.md"

    def push(device):
        assert device._upload_unit(unit, remote, device._user_custom_path, object())

    def pull(device):
        if unit == "user-custom":
            assert device._download_user_custom_merge()
        else:
            provider = cs.SyncContentProvider("assistant_hub", "助手", str(device._user_custom_path), remote)
            assert device._download_provider_merge(provider)

    a_file.write_text("base")
    push(a)
    pull(b)
    b_file.write_text("B edit")
    with patch.object(b, "_put_file", return_value=(False, None)):
        assert not b._upload_unit(unit, remote, b._user_custom_path, object())
    a_file.write_text("A edit")
    push(a)
    push(b)
    pull(a)
    assert a_file.read_text() == b_file.read_text() == "B edit"
    assert b"A edit" in [data for path, data in cloud.items() if path.startswith("drifox/conflicts/")]


def test_share_records_collide_delete_and_restart(devices, share_file_provider):
    open_device, cloud = devices
    a, b = open_device("a"), open_device("b")
    for device, title in ((a, "A"), (b, "B")):
        path = share_file_provider.path(device._config_path.parent)
        path.parent.mkdir()
        path.write_text(json.dumps([{"id": 1, "title": title}]))

    def push(device):
        path = share_file_provider.path(device._config_path.parent)
        assert device._upload_unit("ext:file:share_records", share_file_provider.remote_path, path, object())

    a_path = share_file_provider.path(a._config_path.parent)
    b_path = share_file_provider.path(b._config_path.parent)
    push(a)
    push(b)
    assert a._download_provider_merge(share_file_provider)
    rows = json.loads(a_path.read_bytes())
    assert {row["title"] for row in rows} == {"A", "B"}
    assert len({row["id"] for row in rows}) == 2
    assert next(row["id"] for row in rows if row["title"] == "A") == 1
    assert a._unit_content_hash("ext:file:share_records", a_path) == a._content_hashes["ext:file:share_records"]
    a_path.write_text(json.dumps([row for row in rows if row["title"] == "B"]))
    a = open_device("a")
    assert a._download_provider_merge(share_file_provider)
    push(a)
    assert b._download_provider_merge(share_file_provider)
    assert [r["title"] for r in json.loads(b_path.read_bytes())] == ["B"]
    assert [r["title"] for r in json.loads(cloud[share_file_provider.remote_path])] == ["B"]
    assert json.loads(b_path.read_bytes())[0]["id"] == 1


def test_bad_share_payload_does_not_advance_cache(svc, share_file_provider):
    path = share_file_provider.path(svc._config_path.parent)
    path.parent.mkdir()
    path.write_bytes(b"[]")
    with patch.object(svc, "_read_remote_bytes", return_value=(b"invalid", "new")):
        assert not svc._download_provider_merge(share_file_provider)
    assert svc._ext_remote_sha.get("file:share_records") is None
    assert path.read_bytes() == b"[]"


def test_offline_change_is_scheduled_after_restart(devices, share_file_provider):
    from plugins.integrations.sync import config_sync as cs

    open_device, cloud = devices
    service = open_device("b")
    path = share_file_provider.path(service._config_path.parent)
    path.parent.mkdir()
    path.write_bytes(b"[]")
    assert service._upload_unit("ext:file:share_records", share_file_provider.remote_path, path, object())
    path.write_bytes(b'[{"id": 1, "title": "offline"}]')
    service = open_device("b")
    service._config_remote_sha = "cfg"
    get_sha = service._get_remote_file_sha
    service._get_remote_file_sha = lambda path, client=None: "cfg" if path == cs.REMOTE_PATH else get_sha(path)
    service._check_remote_file = lambda path: path in cloud
    with patch.object(service, "_schedule_upload_retry") as retry:
        assert service._do_download()
        retry.assert_called()
    assert service._ext_dirty["file:share_records"]
    service._initial_sync_completed = True
    with patch.object(service, "_drive", MagicMock()):
        assert service._do_upload()
    assert json.loads(cloud[share_file_provider.remote_path]) == [{"id": 1, "title": "offline"}]
    assert not service._ext_dirty["file:share_records"]


def test_failed_assistant_download_marks_round_incomplete(svc):
    from plugins.integrations.sync import config_sync as cs

    provider = cs.SyncContentProvider("assistant_hub", "助手", str(svc._user_custom_path), "assistant.zip")
    svc._config_remote_sha = "unchanged"
    with (
        patch.object(cs, "list_sync_content_providers", return_value=[provider]),
        patch.object(svc, "_get_remote_file_sha", return_value="unchanged"),
        patch.object(svc, "_check_remote_file", side_effect=lambda path: path == provider.remote_path),
        patch.object(svc, "_download_provider_merge", return_value=False),
    ):
        assert not svc._do_download()
    assert svc._pending_sync_message is None


def test_legacy_share_delete_before_first_merge(svc, monkeypatch, share_file_provider):
    share_records = share_file_provider.file_adapter.db

    monkeypatch.setattr(share_records, "get_app_data_dir", lambda: svc._config_path.parent)
    path = share_file_provider.path(svc._config_path.parent)
    path.parent.mkdir()
    old = b'[{"id": 1, "title": "old"}]'
    path.write_bytes(old)
    assert share_records.delete_record(1)
    assert share_records.insert_record("session", "new", "md")
    with patch.object(svc, "_read_remote_bytes", return_value=(old, "stale")):
        assert svc._download_provider_merge(share_file_provider)
    rows = json.loads(path.read_bytes())
    assert [row["title"] for row in rows] == ["new"]
    assert rows[0]["sync_id"]


def test_records_disk_failure_can_retry_same_remote_version(svc, share_file_provider):
    share_records = share_file_provider.file_adapter.db

    path = share_file_provider.path(svc._config_path.parent)
    remote = b'[{"id": 1, "title": "cloud"}]'
    with patch.object(svc, "_read_remote_bytes", return_value=(remote, "new")):
        with patch.object(share_records, "replace_bytes", side_effect=OSError("disk full")):
            assert not svc._download_provider_merge(share_file_provider)
        assert svc._ext_remote_sha.get("file:share_records") is None
        assert svc._download_provider_merge(share_file_provider)
    assert svc._ext_remote_sha.get("file:share_records") == "new"
    assert path.read_bytes() == remote


def test_invalid_local_config_is_not_uploaded(svc):
    svc._config_path.write_bytes(b'{"UI":')
    client = MagicMock()
    assert not svc._upload_unit("app.config", "drifox/app.config", svc._config_path, client)
    client.post.assert_not_called()
    client.put.assert_not_called()


def test_share_records_migrates_existing_sync_state(svc, share_file_provider):
    svc._sha_cache_path.write_text(json.dumps({
        "records_sha": "old-sha",
        "content_hashes": {"share_records": "old-hash"},
        "merge_bases": ["share_records"],
    }))
    svc._load_sha_cache()
    assert svc._get_cached_remote_sha("ext:file:share_records") == "old-sha"
    assert svc._content_hashes["ext:file:share_records"] == "old-hash"
    assert "ext:file:share_records" in svc._merge_bases
    assert not svc._remote_is_current("ext:file:share_records", "old-sha")


def test_disabled_plugin_keeps_legacy_state_until_registered(svc, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    fresh_registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", fresh_registry)
    plugin = Path(__file__).resolve().parents[2] / "plugins" / "share-history"
    svc._sha_cache_path.write_text(
        json.dumps(
            {
                "records_sha": "old",
                "content_hashes": {"share_records": "hash"},
                "merge_bases": ["share_records"],
            }
        )
    )
    svc._load_sha_cache()
    svc._save_sha_cache()
    assert json.loads(svc._sha_cache_path.read_bytes())["records_sha"] == "old"
    assert fresh_registry.load_plugin("share-history", plugin)
    try:
        svc._unit_local_paths()
        unit = "ext:file:share_records"
        assert svc._get_cached_remote_sha(unit) == "old"
        assert svc._content_hashes[unit] == "hash"
        assert unit in svc._merge_bases
        svc._save_sha_cache()
        assert "records_sha" not in json.loads(svc._sha_cache_path.read_bytes())
    finally:
        fresh_registry.unload_plugin("share-history")
