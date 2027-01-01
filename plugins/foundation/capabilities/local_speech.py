"""桌面本机听写。插件只能提供录音字节，不能指定文件、程序或网关。"""

import io
import os
import platform
import re
import subprocess
import sys
import time
import wave
from functools import cache
from pathlib import Path
from threading import Event


@cache
def _command() -> tuple[str, ...]:
    if sys.platform != "darwin" or int(platform.mac_ver()[0].split(".")[0] or 0) < 26:
        return ()
    if getattr(sys, "frozen", False):
        helper = Path(sys.executable).resolve().parents[1] / "Helpers" / "drifox-bot-speech"
        return (str(helper),) if helper.is_file() and os.access(helper, os.X_OK) else ()
    source = Path(__file__).resolve().parents[3] / "native" / "bot-speech" / "main.swift"
    if source.is_file() and Path("/usr/bin/xcrun").is_file():
        return ("/usr/bin/xcrun", "swift", str(source))
    return ()


def _pcm(audio: bytes) -> tuple[bytes, int, int]:
    if not isinstance(audio, bytes) or len(audio) > 13 * 1024**2:
        raise ValueError("录音过长或格式不正确。")
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            rate, channels, frames = wav.getframerate(), wav.getnchannels(), wav.getnframes()
            if (
                rate not in (16000, 44100, 48000)
                or channels not in (1, 2)
                or wav.getsampwidth() != 2
                or not 0 < frames <= rate * 65
            ):
                raise ValueError("本机听写需要 16 位单声道或双声道 PCM 录音，最长 65 秒。")
            pcm = wav.readframes(frames)
            if len(pcm) != frames * channels * 2:
                raise ValueError("录音不完整，请重新录音。")
            return pcm, rate, channels
    except (EOFError, wave.Error) as exc:
        raise ValueError("无法读取录音，请重新录音。") from exc


def local_speech(
    action: str, audio: bytes = b"", *, locale: str = "system", cancelled: Event | None = None
) -> str | bool:
    """available 只检查程序。check 和 transcribe 在调用插件的工作线程执行。"""
    command = _command()
    if action == "available":
        return bool(command)
    if action not in ("check", "transcribe") or locale not in ("system", "zh_CN"):
        raise ValueError("不支持的本机听写操作。")
    if not command:
        raise RuntimeError("本机听写不可用，请检查系统版本和听写组件。")
    if cancelled is not None and cancelled.is_set():
        return ""
    payload: bytes | None = None
    if action == "check":
        args = [*command, "--check", locale]
    else:
        payload, rate, channels = _pcm(audio)
        args = [*command, "--pcm", locale, str(rate), str(channels)]
    deadline = time.monotonic() + 45
    try:
        with subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as process:
            try:
                while True:
                    if cancelled is not None and cancelled.is_set():
                        return ""
                    if time.monotonic() >= deadline:
                        raise RuntimeError("本机听写超时，请重试。")
                    try:
                        output, _ = process.communicate(payload, timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        # communicate 可继续等待已开始的管道输入，不能重复喂入音频。
                        payload = None
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
    except OSError as exc:
        raise RuntimeError("无法启动本机听写，请检查系统听写和应用安装。") from exc
    if process.returncode == 69:
        raise RuntimeError("本机没有所需语言的听写模型，请在系统设置中启用听写。")
    if process.returncode:
        raise RuntimeError("本机听写未能完成，请重试或手动选择语音服务。")
    return re.sub(r"[ \t]+([，。？！、；：])", r"\1", output.decode("utf-8").strip())
