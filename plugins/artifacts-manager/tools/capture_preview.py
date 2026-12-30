"""经会话已授权的 bash 在独立浏览器中预览本地网页，绝不采集桌面。"""

import os
import re
import shlex
import time
from pathlib import Path
from uuid import uuid4

from drifox_zero.sdk import ToolResult

_MEDIA = (
    ("preview.png", "页面预览", b"\x89PNG\r\n\x1a\n"),
    ("motion.mp4", "播放录屏", b"ftyp"),
    ("motion.webm", "播放录屏", b"\x1aE\xdf\xa3"),
    ("motion.gif", "动画预览", b"GIF8"),
)

_SCHEMA = {
    "type": "function",
    "function": {
        "name": "capture_preview",
        "description": (
            "为复杂独立网页或指定要实拍的页面生成截图并登记。简单 UI 方案按 visualization 行内展示即可。"
            "video 额外录约 6 秒，优先 H.264 MP4，不可用时回退 WebM 或 GIF。"
            "仅支持项目内静态 HTML 与本地资源，无登录态、无外网，不录系统桌面。"
            "通过会话 bash 使用 Python Playwright，返回可在进展和最终答复复用的 Markdown。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "本次交付的本地 HTML 相对路径，如 index.html"},
                "mode": {"type": "string", "enum": ["auto", "video", "image"], "description": "默认 auto 自动识别动效"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
}

# 在命令工具内运行，沿用会话权限、取消、超时和工作目录。不从工作目录导入 Python 模块。
_SCRIPT = r"""
import base64, io, mimetypes, os, re, shutil, site, subprocess, sys, time
from pathlib import Path
from urllib.parse import unquote, urlsplit
sys.path.append(site.getusersitepackages())
try:
    from playwright.sync_api import sync_playwright, Error
except ModuleNotFoundError as e:
    # Windows 项目虚拟环境常没有 Playwright，尝试系统 Python 一次。
    if e.name != 'playwright' or sys.platform != 'win32' or len(sys.argv) != 4:
        raise
    sys.exit(subprocess.call(['py', '-3', *sys.orig_argv[1:], 'retry']))

root = Path.cwd().resolve()
source = (root / sys.argv[1]).resolve(strict=True)
source.relative_to(root)
if source.suffix.lower() not in ('.html', '.htm') or any(p.startswith('.') for p in source.relative_to(root).parts):
    raise ValueError('invalid preview path')
dest = root / sys.argv[2]
dest.mkdir()
video = sys.argv[3] == 'video'
if sys.argv[3] == 'auto':
    with source.open('rb') as html:
        video = bool(re.search(rb'requestAnimationFrame|@keyframes|\.animate\(|setInterval\(',html.read(524288)))
origin = 'https://preview.invalid/'
formats = {'.html', '.htm', '.js', '.mjs', '.css', '.svg', '.jpg', '.jpeg', '.gif', '.png',
           '.webp', '.avif', '.woff', '.woff2', '.ttf', '.ico', '.wasm', '.webm', '.mp4'}
def serve(route):
    url = route.request.url
    if url.startswith(origin) and route.request.method == 'GET':
        name = unquote(urlsplit(url).path[1:])
        if not any(x.startswith('.') for x in Path(name).parts):
            f = (root / name).resolve()
            if (f.suffix.lower() in formats and root in f.parents and f.is_file()
                    and not any(p.startswith('.') for p in f.relative_to(root).parts)
                    and f.stat().st_size <= 32*1024*1024):
                return route.fulfill(path=str(f), content_type=mimetypes.guess_type(f.name)[0] or 'application/octet-stream',
                    headers={'Content-Security-Policy': "default-src 'self' data: blob: 'unsafe-inline'; object-src 'none'; frame-src 'none'; form-action 'none'"})
    route.abort()

def encode_mp4(ffmpeg):
    src = dest/'motion.webm'
    if not ffmpeg or not src.is_file():
        return
    tmp = dest/'encoding.mp4'
    try:
        subprocess.run([ffmpeg,'-nostdin','-v','error','-n','-protocol_whitelist','file','-i',str(src),
            '-an','-c:v','libx264','-preset','veryfast','-crf','18','-pix_fmt','yuv420p',
            '-movflags','+faststart',str(tmp)], check=True, timeout=15)
        with tmp.open('rb') as f:
            if f.read(12)[4:8] != b'ftyp':
                return
        tmp.replace(dest/'motion.mp4')
        src.unlink()
    except (OSError, subprocess.SubprocessError):
        print('MP4 encoding unavailable')
    finally:
        tmp.unlink(missing_ok=True)

def browser_video(browser, page):
    # 无 Playwright ffmpeg 时用空白页编码。只传入当前标签页的图像，不请求摄像头或桌面权限。
    encoder = browser.new_page()
    try:
        ext = encoder.evaluate('''() => {
            const c = document.createElement('canvas');
            c.width = 1280; c.height = 720;
            const ctx = c.getContext('2d');
            const mp4 = 'video/mp4;codecs=avc1.42001f';
            const mimeType = MediaRecorder.isTypeSupported(mp4) ? mp4 : 'video/webm';
            const r = new MediaRecorder(c.captureStream(12), {mimeType});
            window.addFrame = async data => {
                const img = new Image();
                img.src = 'data:image/jpeg;base64,'+data;
                await img.decode();
                ctx.drawImage(img, 0, 0);
                if (r.state === 'inactive') r.start();
            };
            window.finish = () => new Promise((ok, fail) => {
                setTimeout(()=>fail(Error('encoder timeout')),5000);
                r.ondataavailable = e => {
                    const reader = new FileReader();
                    reader.onload = () => ok(reader.result.split(',')[1]);
                    reader.readAsDataURL(e.data);
                };
                r.stop();
            });
            return mimeType === mp4 ? 'mp4' : 'webm';
        }''')
        start = time.monotonic()
        for i in range(72):
            if time.monotonic() - start > 6:
                break
            page.wait_for_timeout(max(0, i*1000/12 - (time.monotonic()-start)*1000))
            data = page.screenshot(type='jpeg', quality=89)
            encoder.evaluate("d => addFrame(d)", base64.b64encode(data).decode())
        video_data = base64.b64decode(encoder.evaluate("()=>finish()"))
        if not video_data:
            raise RuntimeError('empty video')
        (dest/('motion.'+ext)).write_bytes(video_data)
    finally:
        encoder.close()

def frames(page):
    from PIL import Image
    shots = []
    start = time.monotonic()
    for i in range(48):
        page.wait_for_timeout(max(0, 125*i - (time.monotonic()-start)*1000))
        frame = Image.open(io.BytesIO(page.screenshot(type='jpeg', quality=85)))
        frame.thumbnail((800, 450))
        shots.append(frame.convert('P', palette=1))
    shots[0].save(dest/'motion.gif', save_all=True, append_images=shots[1:], loop=0,
                  duration=max(125,int((time.monotonic()-start)*1000/len(shots))))

with sync_playwright() as pw:
    try:
        browser = pw.chromium.launch(headless=True)
    except Error:
        browser = pw.chromium.launch(channel='chrome', headless=True)
    options = dict(viewport={'width':1280,'height':720}, accept_downloads=False, service_workers='block')
    movie = False
    ffmpeg = os.getenv('DRIFOX_FFMPEG') or shutil.which('ffmpeg')
    if video and ffmpeg:
        ctx = None
        try:
            ctx = browser.new_context(**options, record_video_dir=str(dest), record_video_size=options['viewport'])
            page = ctx.new_page()
            movie = True
        except Error:
            if ctx:
                ctx.close()
    if not movie:
        ctx = browser.new_context(**options)
        page = ctx.new_page()
    ctx.route('**/*', serve)
    page.set_default_timeout(10000)
    page.on('popup', lambda p: p.close())
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    response = page.goto(origin+source.relative_to(root).as_posix(), wait_until='load')
    if not response or not response.ok:
        raise RuntimeError('preview load failed')
    page.wait_for_timeout(1100)
    page.screenshot(path=str(dest/'preview.png'))
    recording = page.video
    if movie:
        page.wait_for_timeout(5000)
    elif video:
        try:
            browser_video(browser, page)
        except (Error, RuntimeError, ValueError):
            try:
                frames(page)
            except ImportError:
                print('recording unavailable')
    ctx.close()
    if movie and recording:
        recording.save_as(str(dest/'motion.webm'))
        recording.delete()
    browser.close()
    if video:
        encode_mp4(ffmpeg)
    print("video:" if video else "image:", "page errors:",len(errors))
"""


def _command(relative: str, folder: str, mode: str) -> str:
    if os.name == "nt":
        # cmd.exe 的 -c 参数不能包含换行，路径限于下面校验过的字符。
        script = repr(_SCRIPT).replace('"', r"\x22")
        return f'python -I -c "exec({script})" "{relative}" {folder} {mode}'
    return shlex.join(["python3", "-I", "-c", _SCRIPT, relative, folder, mode])


def _capture_impl(tool_ctx, path="", mode="auto", **kwargs):
    dispatch = tool_ctx.get("dispatch_tool")
    if not dispatch or not tool_ctx.get("workdir"):
        return ToolResult(False, error="当前会话无可用的命令执行通道或工作目录")
    if mode not in ("auto", "image", "video") or not isinstance(path, str):
        return ToolResult(False, error="需要本地 HTML 路径和有效的预览模式")
    root = Path(tool_ctx["workdir"]).resolve()
    try:
        source = (root / path).resolve(strict=True)
        relative = source.relative_to(root).as_posix()
        if (
            source.suffix.lower() not in (".html", ".htm")
            or not source.is_file()
            or not re.fullmatch(r"[\w ./()-]+", relative)
            or any(p.startswith(".") for p in Path(relative).parts)
        ):
            raise ValueError
    except OSError, ValueError:
        return ToolResult(False, error="只能预览当前项目内可读的普通 HTML 成品")
    folder = "preview-" + uuid4().hex[:12]
    try:
        args = {
            "command": _command(relative, folder, mode),
            "description": f"在独立浏览器预览 {relative}，保存页面截图" + ("与动效录屏" if mode != "image" else ""),
            "timeout": 45,
        }
        run = dispatch("bash", args, time.monotonic() + 55)
    except (InterruptedError, PermissionError, TimeoutError) as exc:
        return ToolResult(False, error=str(exc))
    except Exception as exc:
        return ToolResult(
            False, error=f"预览失败，请检查当前命令环境中的 Python Playwright 和 Chromium：{str(exc)[:320]}"
        )
    items = []
    lines = []
    for name, label, header in _MEDIA:
        f = root / folder / name
        try:
            if f.resolve() != f or not f.is_file() or (size := f.stat().st_size) <= len(header):
                continue
            with f.open("rb") as media:
                if name.endswith(".mp4"):
                    # ISO BMFF 的第一个 box 以 4 字节长度开头，后面才是 ftyp。
                    box_size = int.from_bytes(media.read(4), "big")
                    if not 16 <= box_size < size:
                        continue
                if media.read(len(header)) != header:
                    continue
        except OSError:
            continue
        items.append({"path": str(f), "description": label, "size": size})
        prefix = "" if name.endswith((".mp4", ".webm")) else "!"
        lines.append(f"{prefix}[{label}]({f.as_uri()})")
        if name == "motion.webm":
            lines.append("H.264 MP4 编码不可用，已保留 WebM。可配置支持 libx264 的 FFmpeg。")
        if name != "preview.png":
            break
    if not items or not items[0]["path"].endswith(".png"):
        return ToolResult(False, error="未找到本轮预览文件，请检查浏览器环境和页面路径")
    output = str(run.get("text", ""))
    if (mode == "video" or "video:" in output) and len(items) == 1:
        lines.append("本次只生成了截图。录屏不可用，检查 Playwright ffmpeg 或 Pillow。")
    if re.search(r"page errors: [1-9]", output):
        return ToolResult(False, error="页面运行时报错，先检查控制台并修正，再生成交付预览")
    return ToolResult(
        True,
        content="已生成并登记页面预览，可按需引用以下成果。\n" + "\n".join(lines),
        artifacts=items,
    )


def register(registry):
    registry.register(
        "capture_preview",
        _SCHEMA,
        impl=_capture_impl,
        danger="safe",  # 真正的命令仍由 nested dispatch 逐次审批
        icon="folder",
        cn_name="预览网页",
        group="工具编排",
        description="在独立浏览器中生成本地网页预览",
        preview=lambda args: args.get("path", ""),
        metadata={
            "nested_tools": {"bash": "plugin:system-core"},
            "nested_mode": "session",
            "legacy_services": (),
            "ordered_calls": True,
            "permission_arg": "path",
        },
    )
