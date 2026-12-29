"""本地视频封面：供文件预览和成果栏的后台任务调用，不改变播放器状态。"""

import math
import os
import shutil
import subprocess
import sys

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage


def _choose(frames):
    """通常只解一帧；遇到黑场再往后取。没有更好的帧时保留原图。"""
    first = b""
    for data in frames:
        image = QImage.fromData(data)
        if image.isNull():
            continue
        first = first or data
        sample = image.scaled(24, 16, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        if any(sample.pixelColor(x, y).value() > 24 for y in range(16) for x in range(24)):
            return data
    return first


def _mac_poster(path, side):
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
        generator.setMaximumSize_((side, side))
        # 默认容差可能为几个不同时刻反复返回同一张黑色关键帧。
        generator.setRequestedTimeToleranceBefore_(CoreMedia.kCMTimeZero)
        generator.setRequestedTimeToleranceAfter_(CoreMedia.kCMTimeZero)
        duration = CoreMedia.CMTimeGetSeconds(asset.duration())
        if not math.isfinite(duration) or duration <= 0:
            duration = 10.0

        def frames():
            for seconds in (0, min(0.5, duration * 0.3), min(2, duration * 0.7), min(6, duration * 0.9)):
                time = CoreMedia.CMTimeMakeWithSeconds(seconds, 600)
                image, *_ = generator.copyCGImageAtTime_actualTime_error_(time, None, None)
                if image is None:
                    continue
                data = Foundation.NSMutableData.data()
                dest = Quartz.CGImageDestinationCreateWithData(data, "public.png", 1, None)
                Quartz.CGImageDestinationAddImage(dest, image, None)
                if Quartz.CGImageDestinationFinalize(dest):
                    yield bytes(data)

        return _choose(frames())


def _ffmpeg_frames(ffmpeg, path, side):
    scale = f"scale='min(iw,{side})':'min(ih,{side})':force_original_aspect_ratio=decrease"
    for seconds in (0, 0.5, 2, 6):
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
                    "-ss",
                    str(seconds),
                    "-i",
                    path,
                    "-frames:v",
                    "1",
                    "-vf",
                    scale,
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
        except OSError, subprocess.TimeoutExpired:
            return
        if result.returncode or not result.stdout:
            return
        yield result.stdout


def video_poster(path, *, max_side=384) -> bytes:
    """返回原比例 PNG。无可用解码器时保留调用方的播放入口。"""
    if not os.path.isfile(path):
        return b""
    path = os.path.abspath(path)
    side = max(1, min(1920, int(max_side)))
    if sys.platform == "darwin":
        try:
            if data := _mac_poster(path, side):
                return data
        except Exception:
            # PyObjC 为可选依赖，AVFoundation 也不支持所有容器。
            pass
    ffmpeg = os.environ.get("DRIFOX_FFMPEG") or shutil.which("ffmpeg")
    return _choose(_ffmpeg_frames(ffmpeg, path, side)) if ffmpeg else b""
