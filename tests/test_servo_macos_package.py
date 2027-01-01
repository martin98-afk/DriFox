"""macOS 打包必须保留宿主、插件以及间接依赖的相对布局。"""

import io
import plistlib
from pathlib import Path
from types import SimpleNamespace

import pytest

import build
from tools import fetch_servo_host, servo_macos_runtime


@pytest.mark.parametrize("override", [None, "0"])
def test_macos_launch_environment_preserves_custom_settings(tmp_path, monkeypatch, override):
    monkeypatch.setattr(build.platform, "system", lambda: "Darwin")
    signed = []

    def sign(cmd, **kwargs):
        signed.append(cmd)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(build.subprocess, "run", sign)
    plist = tmp_path / "Drifox.app" / "Contents" / "Info.plist"
    plist.parent.mkdir(parents=True)
    env = {"CUSTOM": "keep"}
    if override is not None:
        env["MallocSpaceEfficient"] = override
    plist.write_bytes(plistlib.dumps({"LSEnvironment": env}))
    for _ in range(2):
        build.inject_macos_info_plist(str(tmp_path / "Drifox"))
        info = plistlib.loads(plist.read_bytes())
        assert info["NSMicrophoneUsageDescription"]
        expected = (
            env
            if override is not None
            else {
                **env,
                "MallocSpaceEfficient": "1",
                "DRIFOX_BUNDLE_MALLOC_DEFAULT": "1",
            }
        )
        assert info["LSEnvironment"] == expected
    assert len(signed) == 2


def test_macos_cleanup_removes_dangling_bundle_aliases_only(tmp_path, monkeypatch):
    monkeypatch.setattr(build.platform, "system", lambda: "Darwin")
    contents = tmp_path / "Drifox.app/Contents"
    frameworks, resources = contents / "Frameworks", contents / "Resources"
    (frameworks / "PIL").mkdir(parents=True)
    (frameworks / "PIL/image.dylib").touch()
    # 图片压缩依赖 PIL，清理冗余库时必须保留它及其有效链接。
    (frameworks / "scipy").mkdir()
    (frameworks / "scipy/unused.dylib").touch()
    (frameworks / "unused.dylib").symlink_to("scipy/unused.dylib")
    resources.mkdir()
    cache = resources / "plugins/plugin-hub/ui/__pycache__"
    cache.mkdir(parents=True)
    (cache / "old.pyc").touch()
    (cache.parent / "page.py").touch()
    (resources / "PIL").symlink_to("../Frameworks/PIL", target_is_directory=True)
    (resources / "image.dylib").symlink_to("PIL/image.dylib")
    (resources / "scipy").symlink_to("../Frameworks/scipy", target_is_directory=True)
    (resources / "unused.dylib").symlink_to("scipy/unused.dylib")
    (frameworks / "keep").touch()
    (resources / "keep").symlink_to("../Frameworks/keep")
    build.post_build_cleanup(str(tmp_path / "Drifox"))
    assert not cache.exists() and (cache.parent / "page.py").is_file()
    assert (resources / "PIL").is_symlink() and (resources / "PIL").is_dir()
    assert (resources / "image.dylib").is_symlink() and (resources / "image.dylib").is_file()
    assert not (resources / "scipy").is_symlink()
    assert not (resources / "unused.dylib").is_symlink()
    assert not (frameworks / "unused.dylib").is_symlink()
    assert (resources / "keep").is_file() and (resources / "keep").is_symlink()


def test_macos_fetch_uses_pinned_host_and_installs_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_servo_host, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(fetch_servo_host.platform, "machine", lambda: "arm64")
    requests = []
    destinations = []

    def download(request, timeout):
        requests.append(request.full_url)
        return io.BytesIO(b"servo")

    monkeypatch.setattr(fetch_servo_host.urllib.request, "urlopen", download)
    monkeypatch.setattr(servo_macos_runtime, "fetch_runtime", destinations.append)
    host = fetch_servo_host.fetch(tmp_path)
    tag = (fetch_servo_host.ROOT / "plugins/qt_frontend/resources/servo/VERSION").read_text(encoding="utf-8").strip()
    assert requests[0].endswith(f"/{tag}/drifox-servo-host-macos-arm64")
    assert host.read_bytes() == b"servo"
    assert destinations == [tmp_path / "lib"]


def test_macos_bundle_contains_matching_host_and_libs(tmp_path, monkeypatch):
    def thin(host, libraries):
        assert host == tmp_path / "Drifox/_internal/native/bin/drifox-servo-host"
        for library in libraries:
            assert library.parent == host.parent / "lib"
            library.write_bytes(b"arm64")

    monkeypatch.setattr(build, "_match_macos_servo_arch", thin)
    source = tmp_path / "input"
    lib = source / "lib"
    lib.mkdir(parents=True)
    host = source / "drifox-servo-host"
    host.write_bytes(b"servo")
    names = [Path(item).name for item in servo_macos_runtime.MANIFEST.read_text(encoding="utf-8").splitlines()]
    assert len(names) == len(set(names))
    assert {"libgstplay-1.0.0.dylib", "libgstapplemedia.dylib", "libgstreamer-1.0.0.dylib"} <= set(names)
    for name in names:
        (lib / name).write_bytes(b"library")
    (lib / "unrelated.dylib").touch()
    dist = str(tmp_path / "Drifox")
    packaged = build.install_macos_servo(dist, host)
    assert packaged == tmp_path / "Drifox.app/Contents/Frameworks/native/bin/drifox-servo-host"
    for directory in [packaged.parent, tmp_path / "Drifox/_internal/native/bin"]:
        assert (directory / host.name).read_bytes() == b"servo"
        assert {item.name for item in (directory / "lib").iterdir()} == set(names)
        assert all((directory / "lib" / name).read_bytes() == b"arm64" for name in names)
    assert all((lib / name).read_bytes() == b"library" for name in names)
    (lib / "libgstplay-1.0.0.dylib").unlink()
    with pytest.raises(FileNotFoundError, match="libgstplay"):
        build.install_macos_servo(dist, host)


@pytest.mark.parametrize(
    ("arches", "expected"),
    [(["arm64"], "arm64"), (["x86_64"], "x86_64"), (["x86_64", "arm64"], "universal2")],
)
def test_macos_runtime_follows_servo_architecture(monkeypatch, arches, expected):
    osx = pytest.importorskip("PyInstaller.utils.osx")
    calls = []
    monkeypatch.setattr(osx, "get_binary_architectures", lambda path: (len(arches) > 1, arches))
    monkeypatch.setattr(osx, "binary_to_target_arch", lambda path, arch: calls.append((path, arch)))
    build._match_macos_servo_arch(Path("host"), [Path("a.dylib"), Path("b.dylib")])
    assert calls == [("a.dylib", expected), ("b.dylib", expected)]


def test_rejects_wrong_gstreamer_package_before_unpacking(tmp_path):
    package = tmp_path / "gstreamer.pkg"
    package.write_bytes(b"incomplete")
    with pytest.raises(ValueError, match="SHA-256"):
        servo_macos_runtime.extract_runtime(package, tmp_path / "lib")
    assert not (tmp_path / "lib").exists()


def test_expand_macos_component_payloads(tmp_path, monkeypatch):
    manifest = tmp_path / "manifest"
    manifest.write_bytes(b"libgstplay-1.0.0.dylib\ngstreamer-1.0/libgstapplemedia.dylib\n")
    package = tmp_path / "gstreamer.pkg"
    package.write_bytes(b"package")
    monkeypatch.setattr(servo_macos_runtime, "MANIFEST", manifest)
    monkeypatch.setattr(servo_macos_runtime, "SHA256", servo_macos_runtime.hashlib.sha256(b"package").hexdigest())

    def expand(cmd, check):
        assert cmd[:3] == ["/usr/sbin/pkgutil", "--expand-full", package]
        root = cmd[3]
        assert not root.exists() and check
        for component, name in enumerate(manifest.read_text(encoding="utf-8").splitlines()):
            path = root / f"{component}.pkg" / "Payload" / "lib" / name
            path.parent.mkdir(parents=True)
            path.write_bytes(b"dylib")

    monkeypatch.setattr(servo_macos_runtime.subprocess, "run", expand)
    dest = tmp_path / "output"
    servo_macos_runtime.extract_runtime(package, dest)
    assert sorted(p.name for p in dest.iterdir()) == ["libgstapplemedia.dylib", "libgstplay-1.0.0.dylib"]
