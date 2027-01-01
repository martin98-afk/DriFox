"""按用户操作启用麦克风，复用宿主语音识别实例和系统朗读。音频不进聊天记录。"""

import io
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
import uuid
import wave
from functools import cache, partial
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread

from PyQt5.QtCore import QObject, QTimer
from PyQt5.QtWidgets import QInputDialog, QMessageBox

from . import model

ASR = "speech_recognition"
VOICE_INPUT = "service.voice-input:transcribe"


class SpeechError(ValueError):
    """可直接展示给用户的固定提示，禁止透传服务端响应。"""


@cache
def local_command():
    if sys.platform != "darwin" or int(platform.mac_ver()[0].split(".")[0] or 0) < 26:
        return ()
    if getattr(sys, "frozen", False):
        helper = Path(sys.executable).resolve().parents[1] / "Helpers" / "drifox-bot-speech"
        if helper.is_file() and os.access(helper, os.X_OK):
            return (str(helper),)
        return ()
    source = Path(__file__).resolve().parents[3] / "native" / "bot-speech" / "main.swift"
    if source.is_file() and Path("/usr/bin/xcrun").is_file():
        return ("/usr/bin/xcrun", "swift", str(source))
    return ()


def transcribe_local(wav):
    """只在转写工作线程执行。失败时由用户决定是否换服务，绝不重发录音。"""
    command = local_command()
    if not command:
        raise SpeechError("本机听写不可用，请在自定义里选择语音服务。")
    try:
        with tempfile.TemporaryDirectory(prefix="drifox-speech-") as directory:
            path = Path(directory) / "speech.wav"
            path.write_bytes(wav)
            result = subprocess.run(
                [*command, str(path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=45,
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SpeechError("本机听写未能完成，请重试或切换语音服务。") from exc
    if result.returncode == 69:
        raise SpeechError("本机没有当前语言的听写模型，请在系统设置中启用听写，或切换语音服务。")
    if result.returncode:
        raise SpeechError("本机听写不可用，请重试或切换语音服务。")
    return {"text": result.stdout.decode("utf-8").strip()}


def transcribe_http(request, cfg, wav):
    """语音识别实例使用宿主配置的完整转写端点。地址和认证信息均不进入网页。"""
    boundary = uuid.uuid4().hex
    name = str(cfg["模型名称"])
    body = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{name}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode()
        + wav
        + f"\r\n--{boundary}--\r\n".encode()
    )
    headers = {"Content-Type": "multipart/form-data; boundary=" + boundary}
    if cfg.get("API_KEY"):
        headers["Authorization"] = "Bearer " + cfg["API_KEY"]
    response = request(cfg["API_URL"], method="POST", headers=headers, data=body, timeout=60, max_bytes=1024**2)
    status = response.get("status", 0)
    if status == 402:
        raise SpeechError("语音服务拒绝了转写请求（HTTP 402），请检查服务额度或切换语音服务。")
    if not response.get("ok") or not 200 <= status < 300 or response.get("truncated"):
        raise SpeechError("语音识别请求失败，请检查服务配置和网络。")
    result = json.loads(response["text"])
    if isinstance(result, dict) and (result.get("base_resp") or {}).get("status_code") not in (0, None):
        raise SpeechError("语音服务未完成转写，请检查服务配置或切换语音服务。")
    return result


def recognizer(parent):
    if parent is not None and parent.c.data["prefs"].get("speechSource") != "service" and local_command():
        return "Mac 本机听写 · 录音不上传", transcribe_local
    try:
        providers = [p for p in model.capability("provider.list")() or [] if p.get("capability_type") == ASR]
    except ValueError, RuntimeError:
        providers = []
    if providers:
        choices = [p.get("display_name") or p["id"] for p in providers]
        selected = choices[0]
        if len(choices) > 1:
            selected, ok = QInputDialog.getItem(parent, "语音识别", "选择语音识别服务", choices, editable=False)
            if not ok:
                return None
        provider = providers[choices.index(selected)]
        cfg = model.capability("model.config_for")(provider["id"], capability_type=ASR)
        if cfg and cfg.get("capability_type") == ASR and cfg.get("API_URL") and cfg.get("模型名称"):
            return selected, partial(transcribe_http, model.capability("net.http"), cfg)
        raise ValueError("请检查语音识别实例的地址和模型。")
    try:
        service = model.capability(VOICE_INPUT)
        if service("available"):
            return "语音听写 · 硅基流动", lambda wav: service("transcribe", wav, "Qwen/Qwen3-ASR-1.7B", 60)
    except Exception:
        # 未安装、停用或未授权的社区插件不能阻断文字对话。
        pass
    return ()


def confirm(parent, provider, continuous):
    note = "停顿后自动发送给当前助手并朗读回复，直到挂断或离开对话。" if continuous else "识别文字会先放进草稿。"
    return (
        QMessageBox.question(
            parent,
            "开始语音对话" if continuous else "开始听写",
            f"使用麦克风并将录音交给「{provider}」转写？\n{note}",
            defaultButton=QMessageBox.StandardButton.No,
        )
        == QMessageBox.StandardButton.Yes
    )


class Recording:
    """只在用户明确开始的这一次录音期间持有音频设备。"""

    def __init__(self):
        from PyQt5.QtMultimedia import QAudio, QAudioDeviceInfo, QAudioFormat, QAudioInput

        device = QAudioDeviceInfo.defaultInputDevice()
        if device.isNull():
            raise ValueError("没有找到可用麦克风。")
        fmt = QAudioFormat()
        fmt.setCodec("audio/pcm")
        fmt.setSampleType(QAudioFormat.SampleType.SignedInt)
        fmt.setByteOrder(QAudioFormat.Endian.LittleEndian)
        fmt.setSampleSize(16)
        for rate, channels in ((16000, 1), (48000, 1), (44100, 1), (48000, 2), (44100, 2)):
            fmt.setChannelCount(channels)
            fmt.setSampleRate(rate)
            if device.isFormatSupported(fmt):
                break
        else:
            raise ValueError("麦克风不支持可用的录音格式。")
        self.rate = rate
        self.channels = channels
        self.buffer = bytearray()
        self.started = time.monotonic()
        self.last_sound = 0
        self.audio = QAudioInput(device, fmt)
        self.stream = self.audio.start()
        if not self.stream or self.audio.error() != QAudio.Error.NoError:
            self.close()
            raise ValueError("无法开始录音，请检查系统麦克风权限。")

    def read(self, continuous):
        if self.stream is None or self.audio.error():
            raise ValueError("麦克风连接中断，请检查设备和录音权限。")
        data = bytes(self.stream.readAll())
        self.buffer.extend(data)
        now = time.monotonic()
        if len(data) >= 2:
            samples = memoryview(data)[: len(data) // 2 * 2].cast("h")[::4]
            if sum(v * v for v in samples) > 360**2 * len(samples):
                self.last_sound = now
        if not self.last_sound and now - self.started > 16:
            raise ValueError("没有听到声音，已关闭麦克风。")
        return now - self.started >= 60 or (continuous and self.last_sound and now - self.last_sound >= 1.15)

    def finish(self):
        if not self.buffer or not self.last_sound:
            raise ValueError("没有听到声音，请再试一次。")
        result = io.BytesIO()
        with wave.open(result, "wb") as stream:
            stream.setframerate(self.rate)
            stream.setnchannels(self.channels)
            stream.setsampwidth(2)
            stream.writeframes(self.buffer)
        return result.getvalue()

    def close(self):
        self.audio.stop()
        self.audio.deleteLater()
        self.buffer.clear()


def transcribe(recognize, data, results):
    try:
        result = recognize(data)
        text = str(result.get("text") or "").strip()
        results.put((text, "" if text else "未识别到文字，请再试一次。"))
    except SpeechError as exc:
        results.put(("", str(exc)))
    except Exception:
        results.put(("", "语音识别失败，请检查语音服务和网络。"))


class Speech(QObject):
    def __init__(self, pane):
        super().__init__(pane)
        self.pane = pane
        self.c = pane.c
        self.state = ""
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.recording = self.reader = self.recognize = self.results = None
        self.continuous = False
        self.job = self.scope = ""
        self.c.shutting_down.connect(self.stop)
        self.c.changed.connect(self.changed)

    def report(self, state, *, message="", draft=""):
        self.state = state
        self.pane.emit_web(
            "speech",
            dict(
                state=state,
                call=self.continuous,
                message=message,
                activityId=self.scope,
                draft=draft,
                id=self.c.primary["id"],
            ),
        )

    def control(self, action):
        if action == "stop":
            self.stop()
            return True
        if action == "finish" and self.recording:
            self.finish()
            return True
        if action == "interrupt" and self.continuous and self.state == "waiting" and self.job:
            # 取消会同步触发 changed。先解除这次语音的监听，不停止并行的文字任务。
            current, self.job = self.job, ""
            self.c.api.invoke("team.job.cancel", {"jobId": current})
            if self.continuous and self.state == "waiting":
                self.listen()
            return True
        if action == "next" and self.continuous and self.state in {"paused", "speaking"}:
            self.listen()
            return True
        if action not in ("dictate", "call") or self.state:
            return False
        if self.c.current is not self.c.primary or not self.pane.isVisible() or self.c.closed:
            return False
        continuous = action == "call"
        if continuous:
            model.resolve(self.c.primary)
        scope = self.pane.activity_id
        service = recognizer(self.pane)
        if service is None:
            return False
        if not service:
            return {"setup": True}
        name, recognize = service
        if not confirm(self.pane, name, continuous):
            return False
        if (
            self.c.closed
            or self.c.current is not self.c.primary
            or not self.pane.isVisible()
            or scope != self.pane.activity_id
        ):
            return False
        self.scope = scope
        self.recognize = recognize
        self.continuous = continuous
        self.listen()
        return True

    def listen(self):
        self.silence()
        try:
            self.recording = Recording()
        except (ValueError, RuntimeError, ImportError) as error:
            self.stop(str(error))
            return
        self.report("listening")
        self.timer.start(85)

    def stop_recording(self):
        if self.recording:
            self.recording.close()
            self.recording = None
        self.timer.stop()

    def silence(self):
        if self.reader:
            reader, self.reader = self.reader, None
            reader.stop()
            reader.deleteLater()

    def stop(self, message=""):
        self.stop_recording()
        self.recognize = self.results = None
        self.silence()
        self.continuous = False
        self.job = ""
        self.report("", message=message)

    def finish(self):
        if not self.recording:
            return
        try:
            audio = self.recording.finish()
        except ValueError as exc:
            self.stop(str(exc))
            return
        self.stop_recording()
        self.report("transcribing")
        self.results = SimpleQueue()
        Thread(target=transcribe, args=(self.recognize, audio, self.results), name="bot-dictation", daemon=True).start()
        self.timer.start(100)

    def poll(self):
        if self.recording:
            try:
                if self.recording.read(self.continuous):
                    self.finish()
            except (RuntimeError, ValueError, OSError) as exc:
                self.stop(str(exc))
            return
        if self.results is None:
            return
        try:
            text, error = self.results.get_nowait()
        except Empty:
            return
        self.timer.stop()
        self.results = None
        if error:
            self.stop(error)
        elif not self.continuous:
            self.recognize = None
            self.report("", draft=text)
        else:
            try:
                # 主入口与键盘输入共用话题判断。只有明确打开的活动才固定投递目标。
                result = self.c.submit(self.c.primary, text, [], [], "", False, self.scope, spoken=True)
            except (ValueError, KeyError) as exc:
                self.stop(str(exc))
                return
            self.job = result["id"]
            self.report("waiting")
            self.changed()

    def changed(self):
        if not self.state:
            return
        if self.c.current is not self.c.primary or self.pane.activity_id != self.scope or not self.pane.isVisible():
            self.stop()
            return
        if not self.job:
            return
        job = next((j for j in reversed(self.c.data["jobs"]) if j["id"] == self.job), None)
        if job and job["status"] in ("running", "queued"):
            return
        replies = [
            r
            for r in self.c.primary["chat"]
            if r.get("runId") == self.job and r.get("botId") == self.c.primary["id"] and r.get("text")
        ]
        self.job = ""
        if not job or job["status"] != "completed" or not replies:
            self.stop("语音回复未完成，请查看活动。")
            return
        self.speak(replies[-1]["text"])

    def speak(self, text):
        try:
            from PyQt5.QtTextToSpeech import QTextToSpeech

            if not QTextToSpeech.availableEngines():
                raise RuntimeError
            self.reader = QTextToSpeech(self)
            if self.reader.state() == QTextToSpeech.State.BackendError:
                raise RuntimeError
            self.report("speaking")
            self.reader.stateChanged.connect(self.playback)
            plain = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
            self.reader.say(re.sub(r"[#*\x60]+", "", plain)[:3000])
        except ImportError, RuntimeError:
            self.silence()
            self.report("paused", message="没有可用的系统朗读引擎，请查看文字回复。")

    def playback(self, state):
        if self.reader is None or self.state != "speaking" or self.sender() is not self.reader:
            return
        from PyQt5.QtTextToSpeech import QTextToSpeech

        if state == QTextToSpeech.State.Ready:
            self.report("paused")
            QTimer.singleShot(280, self.resume)
        elif state == QTextToSpeech.State.BackendError:
            self.report("paused", message="系统朗读不可用，请查看文字回复。")

    def resume(self):
        if self.continuous and self.state == "paused":
            self.listen()
