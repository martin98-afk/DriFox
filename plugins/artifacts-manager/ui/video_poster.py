"""后台提取本地视频封面，不启动播放器。"""

import os
import shutil
import subprocess
import sys


def _mac_poster(path: str) -> bytes:
    import AVFoundation
    import CoreMedia
    import Foundation
    import objc
    import Quartz

    with objc.autorelease_pool():
        url = Foundation.NSURL.fileURLWithPath_(path)
        asset = AVFoundation.AVURLAsset.URLAssetWithURL_options_(url, None)
        generator = AVFoundation.AVAssetImageGenerator.assetImageGeneratorWithAsset_(asset)
        generator.setAppliesPreferredTrackTransform_(True)
        generator.setMaximumSize_((384, 384))
        image, *_ = generator.copyCGImageAtTime_actualTime_error_(CoreMedia.kCMTimeZero, None, None)
        if image is None:
            return b""
        data = Foundation.NSMutableData.data()
        dest = Quartz.CGImageDestinationCreateWithData(data, "public.png", 1, None)
        Quartz.CGImageDestinationAddImage(dest, image, None)
        return bytes(data) if Quartz.CGImageDestinationFinalize(dest) else b""


def video_poster(path: str) -> bytes:
    """优先使用 macOS 原生解码。其他环境复用已安装的 FFmpeg，失败保留播放入口。"""
    if not os.path.isfile(path):
        return b""
    path = os.path.abspath(path)
    if sys.platform == "darwin":
        try:
            if data := _mac_poster(path):
                return data
        except Exception:
            # PyObjC 是可选依赖，不同系统对容器和编码的支持也不同。
            pass
    ffmpeg = os.environ.get("DRIFOX_FFMPEG") or shutil.which("ffmpeg")
    if not ffmpeg:
        return b""
    try:
        result = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                "mov,matroska,avi,ogg",
                "-threads",
                "1",
                "-i",
                path,
                "-frames:v",
                "1",
                "-vf",
                "scale=384:384:force_original_aspect_ratio=decrease",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.stdout if result.returncode == 0 else b""
    except OSError, subprocess.TimeoutExpired:
        return b""
