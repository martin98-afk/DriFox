"""页面预览只能通过已授权的会话工具执行，不能仅凭模型或命令输出登记成果。"""

import shutil
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

capture = import_module("plugins.artifacts-manager.tools.capture_preview")
hook = import_module("plugins.artifacts-manager.hooks.visual_delivery").hook


@pytest.fixture
def page(tmp_path, monkeypatch):
    (tmp_path / "网页 1.html").write_bytes(b"<!doctype html><h1>Preview</h1>")
    monkeypatch.setattr(capture, "uuid4", lambda: SimpleNamespace(hex="abcdef0123456789"))
    return {"workdir": str(tmp_path)}


@pytest.mark.parametrize(
    ("mode", "movie", "expected"),
    [
        ("video", "motion.mp4", 2),
        ("video", "motion.webm", 2),
        ("auto", "motion.gif", 2),
        ("image", "", 1),
        ("video", "", 1),
    ],
)
def test_capture_verified_files_only(page, tmp_path, mode, movie, expected):
    def dispatch(name, args, deadline):
        assert name == "bash" and " -I " in args["command"]
        assert args["command"].endswith("preview-abcdef012345 " + mode)
        assert args["timeout"] <= 55
        dest = tmp_path / "preview-abcdef012345"
        dest.mkdir()
        (dest / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\nPNG content")
        if movie == "motion.mp4":
            (dest / movie).write_bytes(b"\x00\x00\x00\x10ftypisom\x00\x00\x00\x01data")
            (dest / "motion.webm").write_bytes(b"\x1aE\xdf\xa3WebM")  # 同时存在时只发布 MP4
        elif movie:
            (dest / movie).write_bytes(b"GIF89a" if movie.endswith("gif") else b"\x1aE\xdf\xa3WebM")
        else:
            (dest / "motion.webm").write_bytes(b"invalid")
            (dest / "motion.mp4").write_bytes(b"\x1aE\xdf\xa3WebM")
        return {"text": ("image" if mode == "image" else "video") + ": page errors: 0"}

    result = capture._capture_impl(dict(page, dispatch_tool=dispatch), path="网页 1.html", mode=mode)
    assert result.success and len(result.artifacts) == expected
    for item in result.artifacts:
        assert Path(item["path"]).as_uri() in result.content
        assert item["size"] == Path(item["path"]).stat().st_size
    assert "![页面预览]" in result.content
    assert ("[播放录屏]" in result.content) == (movie in ("motion.mp4", "motion.webm"))
    assert "![播放录屏]" not in result.content
    assert ("已保留 WebM" in result.content) == (movie == "motion.webm")
    if movie:
        assert Path(result.artifacts[1]["path"]).name == movie
    assert ("![动画预览]" in result.content) == (movie == "motion.gif")
    assert ("只生成了截图" in result.content) == (mode == "video" and not movie)


@pytest.mark.parametrize("failure", [PermissionError, InterruptedError, TimeoutError])
def test_capture_respects_denial_and_cancellation(page, failure):
    def denied(*args):
        raise failure("停止")

    assert not capture._capture_impl(page, "网页 1.html").success
    result = capture._capture_impl(dict(page, dispatch_tool=denied), "网页 1.html")
    assert not result.success and "停止" in result.error and not result.artifacts


def test_reject_unsafe_paths_and_mode(page, tmp_path):
    def dispatch(*args):
        pytest.fail("不应调用命令工具")

    page["dispatch_tool"] = dispatch
    (tmp_path / ".internal.html").write_bytes(b"hidden")
    (tmp_path / "a;echo.html").write_bytes(b"shell")
    for path in (".internal.html", "a;echo.html", "missing.html", ".", __file__, 7):
        assert not capture._capture_impl(page, path).success
    assert not capture._capture_impl(page, "网页 1.html", mode="desktop").success


def test_disallow_link_to_external_html(page, tmp_path):
    work = tmp_path / "project"
    work.mkdir()
    try:
        (work / "page.html").symlink_to(tmp_path / "网页 1.html")
    except OSError:
        pytest.skip("当前环境无法创建符号链接")
    page.update(workdir=str(work), dispatch_tool=lambda *a: pytest.fail("不能访问外部项目"))
    assert not capture._capture_impl(page, "page.html").success


@pytest.mark.parametrize("bad_page", [True, False])
def test_no_publish_on_page_error_or_missing_output(page, tmp_path, bad_page):
    def dispatch(*args):
        dest = tmp_path / "preview-abcdef012345"
        dest.mkdir()
        if bad_page:
            (dest / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\nbody")
        return {"text": "video: page errors: 1" if bad_page else "已生成 preview.png 和 motion.webm"}

    result = capture._capture_impl(dict(page, dispatch_tool=dispatch), "网页 1.html")
    assert not result.success and not result.artifacts


@pytest.mark.skipif(not shutil.which("ffprobe"), reason="需要 ffprobe 检查真实视频流")
def test_recording_is_playable_h264(tmp_path):
    """有 Playwright 和 libx264 时走真实采集，检查编码而非只看扩展名。"""
    pytest.importorskip("playwright.sync_api")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or "libx264 " not in subprocess.run(
        [ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, errors="replace"
    ).stdout:
        pytest.skip("需要带 libx264 的 FFmpeg")
    (tmp_path / "index.html").write_text(
        "<style>@keyframes slide{to{transform:translateX(450px)}}"
        "div{width:80px;height:80px;background:green;animation:slide 2s infinite}</style><div></div>"
    )
    run = subprocess.run(
        [sys.executable, "-I", "-c", capture._SCRIPT, "index.html", "out", "video"],
        cwd=tmp_path, capture_output=True, timeout=45,
    )
    if b"Executable doesn't exist" in run.stderr or b"is not found" in run.stderr:
        pytest.skip("需要 Playwright Chromium 或 Chrome")
    assert run.returncode == 0, run.stderr
    dest = tmp_path / "out"
    assert {f.name for f in dest.iterdir()} == {"preview.png", "motion.mp4"}
    stream = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,pix_fmt",
        "-of", "csv=p=0", str(dest / "motion.mp4"),
    ])
    assert stream.strip() == b"h264,yuv420p"


def test_inline_guide_and_source_reads_dont_request_recording(monkeypatch):
    mod = import_module("plugins.artifacts-manager.hooks.visual_delivery")
    monkeypatch.setattr(mod, "_visual_preference", lambda: True)
    ctx = dict(current_role="primary", tool_result={"success": True, "content": "已生成 motion.webm"})
    guide = hook("BuildSystemPrompt", ctx)
    for key in ("简单 UI", "visualization", "行内", "html", "widget", "复杂独立成品", "H.264 MP4"):
        assert key in guide
    assert "首版界面一旦能运行" not in guide
    assert not hook("PostToolUse", dict(ctx, tool_name_native="read", file="examples.py"))
    assert not hook("PostToolUse", dict(ctx, tool_name_native="programmatic", args={"code": "return tools.read(args)"}))
    assert not hook("PostToolUse", dict(ctx, tool_name_native="capture_preview", message="行内展示就行"))


def test_preview_and_delivery_hints_are_independent():
    ctx = dict(
        current_role="primary",
        session_id="html-test",
        file="index.HTML",
        tool_name_native="write",
        tool_result={"success": True, "content": "ok"},
    )
    hook("PreUserMessage", ctx)
    for message in ["只要文字", "不要截图", "不要录屏", "JSON only", "行内输出", "内联展示", "不用落盘"]:
        assert not hook("PostToolUse", dict(ctx, message=message))
    assert "capture_preview" in hook("PostToolUse", ctx)
    assert not hook("PostToolUse", ctx)
    ready = dict(
        ctx, tool_name_native="capture_preview", tool_result={"success": True, "content": "![页面](/demo.png)"}
    )
    assert "进展正文" in hook("PostToolUse", ready)
    assert not hook("PostToolUse", ready)
    assert not hook("PostToolUse", ctx)
    hook("PreUserMessage", ctx)
    assert "capture_preview" in hook("PostToolUse", ctx)
