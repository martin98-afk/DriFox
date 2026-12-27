"""依赖目录必须每次复查，只读取与当前声明相关的包版本。"""

from drifox_zero import deps_loader
from tools.eol_guard import write_text_keep_eol


def test_recheck_module_and_package_names(tmp_path):
    common = tmp_path / "deps"
    platform = common / deps_loader.current_platform_key()
    platform.mkdir(parents=True)
    (common / "plugins").mkdir()
    (common / "json.py").mkdir()
    write_text_keep_eol(platform / "other.py", "")
    assert deps_loader.deps_paths(tmp_path) == [platform, common]
    write_text_keep_eol(common / "plugins" / "__init__.py", "")
    assert deps_loader.deps_paths(tmp_path) == [platform]
    write_text_keep_eol(platform / "json.py", "")
    assert deps_loader.deps_paths(tmp_path) == []
    (common / "plugins" / "__init__.py").unlink()
    assert deps_loader.deps_paths(tmp_path) == [common]


def test_version_reads_follow_declarations_and_platform_order(tmp_path, monkeypatch):
    common = tmp_path / "deps"
    platform = common / deps_loader.current_platform_key()
    declared = "example_sdk-1.0.dist-info"
    for folder in (common / declared, platform / declared, platform / "other-1.0.dist-info"):
        folder.mkdir(parents=True)
        write_text_keep_eol(folder / "METADATA", "Version: 1.0\n")
    spec = "Example-SDK[http]>=2"
    manifest = {"dependencies": {"pip": {"default": [spec]}}}
    reads = []
    read = deps_loader._read_dist_version
    monkeypatch.setattr(deps_loader, "_read_dist_version", lambda path: reads.append(path) or read(path))
    assert deps_loader.missing_pip_deps(tmp_path, manifest) == [spec]
    assert reads == [platform / declared]
    assert "1.0" in deps_loader.describe_dep_issues(tmp_path, manifest)[0]
    write_text_keep_eol(platform / declared / "METADATA", "Version: 2.0\n")
    assert not deps_loader.missing_pip_deps(tmp_path, manifest)
    assert reads == [platform / declared] * 3
