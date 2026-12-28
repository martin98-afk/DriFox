"""输入媒体分类与视频抽帧。视频走本地解码，不把容器字节当作图片发送。"""

import base64
import math
import os
import shutil
import subprocess

from PyQt5.QtCore import QBuffer, QIODevice, Qt
from PyQt5.QtGui import QImageReader

from ..dependencies import constants

VIDEO_TYPES = (".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".ogv")


def is_media(path: str) -> bool:
    suffix = os.path.splitext(path)[1].lower()
    return suffix in constants.IMAGE_EXTENSIONS or suffix in (".svg", ".ico") or suffix in VIDEO_TYPES


def is_video(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in VIDEO_TYPES


def _run_local(exe, *args):
    try:
        result = subprocess.run(
            [exe, "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,avi,ogg", *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.stdout if result.returncode == 0 else b""
    except (OSError, subprocess.TimeoutExpired):
        return b""


def _video_frame(path, offset):
    ffmpeg = os.environ.get("DRIFOX_FFMPEG") or shutil.which("ffmpeg")
    if not ffmpeg:
        return b""
    return _run_local(
        ffmpeg, "-nostdin", "-threads", "1", "-ss", str(offset), "-i", path,
        "-frames:v", "1", "-vf", "scale=640:640:force_original_aspect_ratio=decrease",
        "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
    )


def video_frames(path, *, poster_only=False):
    """预览只读首帧；视觉输入另采样中段和末段，无法读时长时只发首帧。"""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        return
    first = _video_frame(path, 0)
    if not first:
        return
    yield first
    if poster_only:
        return
    ffmpeg = os.environ.get("DRIFOX_FFMPEG") or shutil.which("ffmpeg")
    probe = shutil.which("ffprobe", path=os.path.dirname(ffmpeg or "")) or shutil.which("ffprobe")
    if not probe:
        return
    raw = _run_local(probe, "-show_entries", "format=duration", "-of", "csv=p=0", path)
    try:
        duration = float(raw)
    except ValueError:
        return
    if math.isfinite(duration) and duration > 0:
        for fraction in (0.5, 0.9):
            if frame := _video_frame(path, round(duration * fraction, 3)):
                yield frame


def extra_media_uris(path):
    if is_video(path):
        for frame in video_frames(path):
            yield "data:image/jpeg;base64," + base64.b64encode(frame).decode("ascii")
        return
    # SVG/ICO 转成通用 PNG，不把原始文件伪装成 PNG。
    reader = QImageReader(path)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > 2048:
        reader.setScaledSize(size.scaled(2048, 2048, Qt.KeepAspectRatio))
    image = reader.read()
    buf = QBuffer()
    if not image.isNull() and buf.open(QIODevice.WriteOnly) and image.save(buf, "PNG"):
        yield "data:image/png;base64," + bytes(buf.data().toBase64()).decode("ascii")
