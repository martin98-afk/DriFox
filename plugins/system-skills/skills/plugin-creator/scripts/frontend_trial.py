"""独立前端试运行。真实桌面只加载草稿副本，使用回环流式应答，不复制个人配置。"""

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class _Server(ThreadingHTTPServer):
    case: dict
    received: bool
    proof: Path


class _Reply(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not isinstance(self.server, _Server):
            raise TypeError("缺少回环配置")
        case = self.server.case
        hit = case["text"] in json.dumps(data["messages"], ensure_ascii=False)
        if hit:
            self.server.received = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        answer = case["expect"] if hit else "回环测试"
        marker = case.get("interrupt")
        long_stream = marker and marker in json.dumps(data["messages"][-1], ensure_ascii=False)
        if long_stream:
            self.server.proof.joinpath("streaming").touch()
        for text in ["段落 "] * 58 + [None] if long_stream else (answer[:4], answer[4:], None):
            chunk = dict(
                id="preview",
                object="chat.completion.chunk",
                model="loopback",
                created=int(time.time()),
                choices=[
                    dict(
                        index=0, delta={"content": text} if text else {}, finish_reason="stop" if text is None else None
                    )
                ],
            )
            try:
                self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode())
                self.wfile.flush()
            except ConnectionError:
                if long_stream:
                    self.server.proof.joinpath("disconnected").touch()
                return
            time.sleep(0.095)
        self.wfile.write(b"data: [DONE]\n\n")


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(data, ensure_ascii=False).encode())


def prepare(base, draft, case, provider):
    probe = base / "plugins" / "trial-observer"
    if draft.name == probe.name:
        raise ValueError("请更换草稿名称")
    shutil.copytree(draft, base / "plugins" / draft.name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    manifest = json.loads((draft / ".drifox-plugin/plugin.json").read_bytes())
    attached = "session.active" in manifest["capabilities"]
    _save(
        probe / ".drifox-plugin/plugin.json",
        dict(
            name=probe.name,
            version="1.0.0",
            api_version=2,
            components={"ui": True},
            capabilities=["window.host", "session.active"] if attached else ["window.host"],
        ),
    )
    (probe / "ui").mkdir()
    shutil.copy2(Path(__file__).with_name("frontend_driver.py"), probe / "ui/__init__.py")
    shutil.copy2(Path(__file__).with_name("frontend_metrics.py"), probe / "ui/metrics.py")
    shutil.copy2(Path(__file__).with_name("frontend_web.py"), probe / "ui/web_driver.py")
    _save(base / "case.json", dict(case, name=draft.name, attached=attached))
    _save(
        base / "app.config",
        {
            "General": {"UseSystemKeyring": False, "SecretMode": "none", "AutoCheckUpdate": False},
            "LLM": {"SelectedModel": "local", "SavedProviders": {"local": provider}},
        },
    )


def desktop(base, host, timeout):
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "PATH",
            "WINDIR",
            "COMSPEC",
            "SYSTEMROOT",
            "LANG",
            "LC_ALL",
            "LC_CTYPE",
            "LD_LIBRARY_PATH",
            "DYLD_LIBRARY_PATH",
            "VIRTUAL_ENV",
            "TMP",
            "TEMP",
            "TMPDIR",
        }
    }
    env.update(
        HOME=str(base),
        USERPROFILE=str(base),
        QT_QPA_PLATFORM="offscreen",
        DRIFOX_DATA_DIR=str(base),
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_SERVO_SWEEP="0",
        PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring",
        DRIFOX_EPHEMERAL_THEME_CACHE="1",
        NO_PROXY="localhost,127.0.0.1,::1",
    )
    if getattr(sys, "frozen", False):
        command = [sys.executable]
    else:
        start = "import runpy,sys; p=sys.argv.pop();sys.path[:0]=[p,p+'/drifox-zero'];runpy.run_path(p+'/main.py',run_name='__main__')"
        command = [sys.executable, "-I", "-B", "-c", start, str(host)]
    try:
        proc = subprocess.run(
            command, cwd=base, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("预览超时，独立进程已终止。请检查阻塞、死循环或模态弹窗。") from exc
    receipt = base / "observation.json"
    result = json.loads(receipt.read_bytes()) if receipt.is_file() else {}
    if proc.returncode or not result.get("ok"):
        log = base / "logs/all.log"
        hints = []
        if log.is_file():
            for line in log.read_text(errors="replace").splitlines():
                if any(
                    k in line
                    for k in (
                        "Failed to load UI",
                        "Error: ",
                        " failed:",
                        "绑定失败",
                        "初始化失败",
                        "Traceback",
                        "试运行",
                    )
                ):
                    hints.append(line[-260:])
        raise ValueError(
            f"前端试运行失败，步骤 {result.get('steps', [])}。{result.get('error', f'子进程退出 {proc.returncode}')}\n"
            + "\n".join(hints[-3:])
        )
    return result


def _fingerprint(folder):
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise ValueError("草稿内不支持链接")
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        digest.update(path.relative_to(folder).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _archive(draft):
    out = draft.parent.parent / "plugin-previews" / draft.name
    if out.resolve() != out:
        raise ValueError("预览输出路径不能为链接")
    return out


def _last(draft):
    out = _archive(draft)
    pointer = out / "passed.json"
    if not pointer.is_file():
        return None
    data = json.loads(pointer.read_bytes())
    folder = out / ("rev-" + data["revision"])
    saved = folder / "source" / draft.name
    if not saved.is_dir() or saved.resolve() != saved or folder.parent != out or _fingerprint(saved) != data["sha256"]:
        raise ValueError("上次通过的试运行副本不可用")
    return saved


def restore(draft):
    """显式恢复，不丢弃失败稿，也不写正式插件目录。"""
    saved = _last(draft)
    if saved is None:
        raise ValueError("没有已通过试运行的版本")
    out = _archive(draft)
    backup = out / ("rejected-" + secrets.token_hex(8))
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        pending = Path(tmp) / draft.name
        shutil.copytree(saved, pending)
        if draft.exists():
            draft.rename(backup)
        try:
            pending.rename(draft)
        except BaseException:
            if backup.exists() and not draft.exists():
                backup.rename(draft)
            raise
    return f"已恢复上次试运行通过的草稿。原草稿如存在则保留在 {backup}，正式插件未变。"


def _publish(draft, base, result, revision, expected):
    out = _archive(draft)
    out.mkdir(parents=True, exist_ok=True)
    folder = out / ("rev-" + revision)
    if _fingerprint(draft) != expected or _fingerprint(base / "plugins" / draft.name) != expected:
        raise ValueError("运行期间草稿发生变化，请重新试运行")
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        pending = Path(tmp) / "candidate"
        shutil.copytree(
            base / "plugins" / draft.name,
            pending / "source" / draft.name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        for shot in ("wide.png", "narrow.png"):
            shutil.copyfile(base / shot, pending / shot)
        if (base / "scenario.png").is_file():
            shutil.copyfile(base / "scenario.png", pending / "scenario.png")
        result["revision"] = revision
        _save(pending / "report.json", result)
        pending.rename(folder)
        pointer = Path(tmp) / "passed.json"
        _save(pointer, dict(revision=revision, sha256=expected))
        pointer.replace(out / "passed.json")
    return folder


def trial(draft, host, steps=None, *, report=None, challenge=None):
    if steps is None:
        steps = []
    if not isinstance(steps, list) or len(steps) > 12:
        raise ValueError("最多 12 个附加动作")
    for step in steps:
        if (
            not isinstance(step, dict)
            or step.get("action") not in ("click", "drag", "type", "enter", "contains", "scroll", "panel")
            or not isinstance(step.get("target"), str)
            or not step["target"].strip()
            or len(step["target"]) > 100
            or not isinstance(step.get("text", ""), str)
            or len(step.get("text", "")) > 512
        ):
            raise ValueError("附加动作需要 action、target 和可选 text")
        pts = step.get("points", [])
        sizes = {"click": (0, 2), "drag": (4,)}.get(step["action"], (0,))
        if (
            not isinstance(pts, list)
            or len(pts) not in sizes
            or any(type(n) not in (int, float) or not 0 <= n <= 1 for n in pts)
        ):
            raise ValueError("points 使用 0 到 1 的相对坐标，click 可传 [x,y]，drag 必须传 [x,y,to_x,to_y]")

    expected = _fingerprint(draft)
    token = secrets.token_hex(3)
    compare = bool(challenge)
    challenge = challenge or token
    case = dict(
        text="请接收我从独立前端发出的测试消息，核对这组随机数字和字母 " + challenge,
        expect=(
            f"收到信号{challenge}。这是一段自动换行校验文字，请确认长消息气泡可以完整阅读。"
            "我们正在验证独立前端在不同窗口大小下的阅读体验。每次调整窗口后，正文都应该根据可用宽度重新分行，"
            "让最后一行也留在可读区域。接下来会切换到另一个会话，检查新会话和当前会话是否相互独立。"
            "完成检查后将退出临时界面，原窗口和后台任务保持原样。以上是本次测试的最后一句。"
        ),
        wait=6,
        steps=steps,
        interrupt=f"停止测试 {challenge}" if compare else "",
    )
    with (
        tempfile.TemporaryDirectory(prefix="drifox-trial-") as tmp,
        _Server(("127.0.0.1", 0), _Reply) as server,
    ):
        server.case = case
        server.received = False
        base = Path(tmp).resolve()
        server.proof = base
        provider = dict(
            provider="openai",
            provider_name="openai",
            模型名称="loopback",
            API_URL=f"http://127.0.0.1:{server.server_port}/v1",
            API_KEY="local",
            认证方式="bearer",
        )
        prepare(base, draft, case, provider)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            result = desktop(base, host, 32)
        except ValueError as exc:
            # 失败图单独存放，绝不改变 passed.json。附带草稿路径，模型可直接定位文件。
            hint = f"草稿 {draft}/ui"
            for name in ("failure.png", "narrow.png", "wide.png"):
                shot = base / name
                if shot.is_file() and not shot.is_symlink() and shot.stat().st_size <= 3 * 1024 * 1024:
                    folder = _archive(draft) / ("failed-" + token)
                    folder.mkdir(parents=True)
                    shutil.copyfile(shot, folder / "failure.png")
                    hint += f"，现场截图 {folder}/failure.png"
                    if report is not None:
                        report.update(ok=False, folder=str(folder))
                    break
            raise ValueError(f"{exc}\n{hint}") from exc
        finally:
            server.shutdown()
            worker.join(timeout=2)
        if not server.received:
            raise ValueError("未通过会话后端发出测试消息")
        folder = _publish(draft, base, result, token, expected)
        if report is not None:
            report.update(result, folder=str(folder))
        return (
            "真实 Qt 离屏试运行通过，回环应答，未访问外部模型、未安装。宽窄气泡可见尺寸、按钮和交互结果 "
            + json.dumps(result, ensure_ascii=False)
            + f"。截图 {folder}/wide.png 和 narrow.png"
        )
