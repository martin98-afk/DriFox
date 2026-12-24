"""源码版后台自测。宿主只管理子进程，Qt 与 pytest 均在隔离进程中启动。"""

from __future__ import annotations

import argparse
import atexit
import html
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from tools.eol_guard import write_text_keep_eol

ROOT = Path(__file__).resolve().parents[1]
CASES = {
    "draft": (
        "项目草稿、附件与无模型发送",
        "test_welcome_layout.py::test_project_drafts_survive_switch_and_blocked_send",
    ),
    "temporary": ("临时会话切换", "test_welcome_layout.py::test_welcome_temporary_scope_round_trip"),
    "settings": ("设置搜索与回车跳转", "test_background_selftest.py::test_settings_navigation"),
    "history": ("侧栏搜索并打开会话", "test_background_selftest.py::test_history_search"),
}
TIMEOUT = 120


def _environment(home: Path, folder: Path) -> dict[str, str]:
    # 不传递宿主的模型凭据、插件目录、pytest 参数或 Qt 平台选择。
    keep = ("PATH", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL", "VIRTUAL_ENV")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        APPDATA=str(home / "AppData"),
        LOCALAPPDATA=str(home / "Local"),
        TMPDIR=str(home),
        TMP=str(home),
        TEMP=str(home),
        QT_QPA_PLATFORM="offscreen",
        QT_QPA_OFFSCREEN_NO_GLX="1",
        DRIFOX_DATA_DIR=str(home / "data"),
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_SERVO_SWEEP="0",
        DRIFOX_SELFTEST_OUTPUT=str(folder),
        PYTHONUTF8="1",
        PYTHONNOUSERSITE="1",
    )
    return env


def _stop_child(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=3)
    except OSError, subprocess.TimeoutExpired:
        if proc.poll() is None:
            if sys.platform == "win32":
                proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)


def _report(result: dict) -> None:
    folder = Path(result["directory"])
    write_text_keep_eol(folder / "report.json", json.dumps(result, ensure_ascii=False, indent=2))
    labels = {"passed": "通过", "failed": "失败", "stopped": "已停止", "timeout": "超时", "pending": "未完成"}
    sections = []
    for row in result["cases"]:
        image = row.get("image")
        preview = f'<a href="{image}"><img src="{image}" alt="测试窗口截图"></a>' if image else ""
        detail = f"<pre>{html.escape(row['error'])}</pre>" if row.get("error") else ""
        sections.append(
            f'<section><h2><span class="{row["status"]}">{labels[row["status"]]}</span>'
            f"{row['title']}</h2><small>{row.get('ms', 0)} ms</small>{detail}{preview}</section>"
        )
    body = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>DriFox 后台自测</title>
<style>
body{font:16px/1.55 system-ui;margin:44px auto;max-width:880px;background:#f5f6fa;color:#182339;padding:0 16px}
section{margin:16px 0;background:white;border:1px solid #dde2e9;padding:20px;border-radius:14px}
h2{font-size:18px;margin:0}span{float:right;color:#b63c22}.passed{color:#16734b}
img{display:block;width:100%;margin-top:16px;border-radius:8px}small{color:#627089}
pre{white-space:pre-wrap;overflow-wrap:anywhere}a{color:#2359b7}
</style><body><small>DRIFOX　/　离屏测试</small>"""
    body += f"<h1>{html.escape(result['summary'])}</h1><p>{html.escape(result.get('error', ''))}</p>"
    body += '<a href="report.json">结构化结果</a> · <a href="pytest.log">运行日志</a>'
    write_text_keep_eol(folder / "report.html", body + "".join(sections) + "</body></html>")


class SelfTest:
    def __init__(self, case: str = "all"):
        self.keys = list(CASES) if case == "all" else [case]
        if not isinstance(case, str) or not all(key in CASES for key in self.keys):
            raise ValueError("可选检查项为 all、" + "、".join(CASES))
        self.folder = Path(tempfile.mkdtemp(prefix="drifox-selftest-")).resolve()
        self.cancel = threading.Event()
        self.started = time.monotonic()
        self.result = None
        self.thread = threading.Thread(target=self._run, name="DriFox-selftest", daemon=True)

    def snapshot(self, status="running", error="") -> dict:
        if self.result is not None:
            return self.result
        rows = []
        for key in self.keys:
            row: dict = {"case": key, "title": CASES[key][0], "status": "pending"}
            evidence = self.folder / f"{key}.json"
            try:
                saved = json.loads(evidence.read_text(encoding="utf-8"))
                if not isinstance(saved, dict) or saved.get("status") not in ("passed", "failed"):
                    raise ValueError("检查结果格式无效")
                row.update(status=saved["status"], ms=int(saved.get("ms", 0)), error=str(saved.get("error", "")))
                if (self.folder / f"{key}.png").is_file():
                    row["image"] = f"{key}.png"
                elif row["status"] == "passed":
                    row.update(status="failed", error="没有获得截图")
            except FileNotFoundError:
                pass
            except (OSError, ValueError, TypeError, OverflowError) as exc:
                row.update(status="failed", error=f"无法读取检查结果 · {exc}")
            rows.append(row)
        passed = sum(r["status"] == "passed" for r in rows)
        if status == "passed" and passed != len(rows):
            status, error = "failed", "部分检查没有完成，请查看运行日志。"
        seconds = round(time.monotonic() - self.started, 1)
        label = {"running": "进行中", "passed": "通过", "failed": "失败", "timeout": "超时", "stopped": "已停止"}
        return {
            "status": status,
            "elapsed_ms": round((time.monotonic() - self.started) * 1000),
            "summary": f"后台自测{label[status]} · {passed}/{len(rows)} 项通过 · {seconds} 秒",
            "cases": rows,
            "error": error,
            "directory": str(self.folder),
            "report": str(self.folder / "report.html") if status != "running" else "",
        }

    def _run(self):
        args = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-m",
            "ui",
            "-p",
            "tools.ui_selftest_worker",
            "-p",
            "no:cacheprovider",
            "--tb=short",
            "--show-capture=no",
            "--color=no",
            *["tests/ui/" + CASES[key][1] for key in self.keys],
        ]
        status, error = "failed", ""
        try:
            with tempfile.TemporaryDirectory(prefix="drifox-qa-", ignore_cleanup_errors=True) as tmp:
                with (self.folder / "pytest.log").open("wb") as log:
                    proc = subprocess.Popen(
                        args,
                        cwd=ROOT,
                        env=_environment(Path(tmp), self.folder),
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                        start_new_session=sys.platform != "win32",
                    )
                    while proc.poll() is None:
                        if self.cancel.wait(0.1) or time.monotonic() - self.started >= TIMEOUT:
                            status = "stopped" if self.cancel.is_set() else "timeout"
                            _stop_child(proc)
                            break
                    else:
                        if proc.returncode == 0:
                            status = "passed"
                        else:
                            error = f"测试进程退出码 {proc.returncode}，请查看 pytest.log。"
        except Exception as exc:
            error = str(exc)
        result = self.snapshot(status, error)
        try:
            _report(result)
        except OSError as exc:
            result.update(status="failed", error=str(exc), report="", summary="自测报告写入失败")
        self.result = result


_lock = threading.Lock()
_current: SelfTest | None = None


def request(action="run", case="all") -> dict:
    """界面使用 start 非阻塞启动，Agent 可用 run 一次取得完整报告。"""
    global _current
    with _lock:
        job = _current
        if action in ("start", "run"):
            if job and job.thread.is_alive():
                return {**job.snapshot(), "busy": True}
            if os.environ.get("DRIFOX_SELFTEST_OUTPUT") or getattr(sys, "frozen", False):
                raise RuntimeError("后台自测需要在源码版主进程中运行")
            if any(importlib.util.find_spec(name) is None for name in ("pytest", "pytestqt", "pytest_timeout")):
                raise RuntimeError("请先在源码目录运行 uv sync --group dev 并重新启动")
            job = SelfTest(case)
            job.thread.start()
            _current = job
        elif action not in ("status", "stop"):
            raise ValueError("未知自测操作")
        if job is None:
            return {"status": "idle", "summary": "尚未运行后台自测"}
        if action == "stop" and job.thread.is_alive():
            job.cancel.set()
            return {**job.snapshot(), "summary": "正在停止后台自测", "stopping": True}
    if action == "run":
        try:
            job.thread.join()
        except KeyboardInterrupt:
            job.cancel.set()
            job.thread.join(timeout=10)
            raise
    return job.snapshot()


@atexit.register
def shutdown():
    if _current and _current.thread.is_alive():
        _current.cancel.set()
        _current.thread.join(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="DriFox 离屏自测")
    parser.add_argument("--case", choices=["all", *CASES], default="all")
    try:
        result = request(case=parser.parse_args().case)
    except (OSError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["status"] == "passed" else 1)
