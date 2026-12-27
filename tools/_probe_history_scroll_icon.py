# -*- coding: utf-8 -*-
"""临时探针：离线 Servo 渲染历史侧栏，滚动并观察图标尺寸是否异常。"""
from __future__ import annotations

import json
import os
import queue
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[1]
HOST = REPO / "native/bin/drifox-servo-host"
sys.path.insert(0, str(REPO))

def load_modules():
    import importlib.util
    base = REPO / "plugins" / "history-manager" / "ui" / "webui"
    spec = importlib.util.spec_from_file_location("hm_tokens", base / "tokens.py")
    tokens = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tokens)
    spec2 = importlib.util.spec_from_file_location("hm_kit_css", base / "kit_css.py")
    kit_css = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(kit_css)
    spec3 = importlib.util.spec_from_file_location("hm_kit_js", base / "kit_js.py")
    kit_js = importlib.util.module_from_spec(spec3)
    spec3.loader.exec_module(kit_js)
    return tokens, kit_css, kit_js


def build_data():
    projects = [f"项目{i}" for i in range(10)]
    rows = []
    for pi, p in enumerate(projects):
        for j in range(3):
            sid = f"{p}-s{j}"
            rows.append({
                "id": sid, "session_id": sid, "title": f"{p} 的会话 {j} 标题",
                "desc": "", "project": p, "branch": "", "team": "", "members": [],
                "selected": pi == 0 and j == 0, "pinned": False, "state": "",
                "unread": False, "meta": "5分钟前",
            })
    rows.insert(0, {
        "id": "team-run-1", "session_id": "", "title": "团队任务 Alpha", "desc": "",
        "project": projects[0], "branch": "", "team": "run-1",
        "members": [
            {"id": "m1", "name": "成员A", "title": "成员A", "desc": "成员A 的任务",
             "state": "", "unread": False, "session_id": "s-m1"},
            {"id": "m2", "name": "成员B", "title": "成员B", "desc": "成员B 的任务",
             "state": "", "unread": False, "session_id": "s-m2"},
        ],
        "selected": False, "pinned": False, "state": "", "unread": False, "meta": "2分钟前",
    })
    rows.insert(1, {
        "id": "team-run-2", "session_id": "", "title": "团队任务 Beta", "desc": "",
        "project": projects[1], "branch": "", "team": "run-2",
        "members": [
            {"id": "m3", "name": "成员C", "title": "成员C", "desc": "",
             "state": "", "unread": False, "session_id": "s-m3"},
        ],
        "selected": False, "pinned": False, "state": "", "unread": False, "meta": "3分钟前",
    })
    return {
        "tab": "history", "rows": rows, "projects": projects, "preferences": {},
        "windowId": "probe", "filter": "__all__", "filterAll": "__all__",
        "finder": True, "embedded": True, "rev": 1,
    }


def build_html(tokens, kit_css, kit_js, data):
    ui = REPO / "plugins/history-manager/ui"
    view_css = (ui / "view.css").read_text(encoding="utf-8")
    view_js = (ui / "view.js").read_text(encoding="utf-8")
    scrollbars = (REPO / "plugins/qt_frontend/resources/web/servo-scrollbars.js").read_text(encoding="utf-8")
    driver = (
        "<script>(function(){"
        "var D = " + json.dumps(data, ensure_ascii=False) + ";"
        "window.QWebChannel = function(transport, cb) {"
        "  cb({objects:{webui:{call:function(m,a,done){"
        "    var v = m === 'data' ? D : {ok:true};"
        "    window.setTimeout(function(){ done(JSON.stringify({ok:true, value:v})); }, 0);"
        "  }, ready:function(){}}}});"
        "};"
        "window.__drifoxConnectChannel({});"
        "window.__drifoxEvents([['data', D]]);"
        "})();</script>"
        "<script>" + scrollbars + "</script>"
    )
    return (
        '<!doctype html><html style="color-scheme:' + tokens.color_scheme() + '"><head><meta charset="utf-8">'
        '<style id="theme">' + tokens.theme_block() + "</style>"
        "<style>" + kit_css.STYLE + "\n" + view_css + "</style></head><body>"
        '<main id="root"></main>'
        "<script>" + kit_js.SCRIPT + "\n" + view_js + "</script>"
        + driver
        + "</body></html>"
    )


class HostProc:
    def __init__(self, host, workdir):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "GST_"))}
        env["DRIFOX_SERVO_PROFILE"] = str(workdir)
        env["GST_REGISTRY"] = str(workdir / "registry.bin")
        env["GST_PLUGIN_SYSTEM_PATH_1_0"] = ""
        self.process = subprocess.Popen(
            [str(host)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=workdir, env=env,
        )
        self.events = []
        self.frames = []
        self.save_dir = None
        self.frame_seq = 0
        self.lock = threading.Lock()
        self.queue = queue.Queue()
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            header = self.process.stdout.read(12)
            if len(header) != 12:
                self.queue.put(("eof", None))
                return
            size, width, height = struct.unpack("<III", header)
            payload = self.process.stdout.read(size)
            if width and height:
                self.frames.append((width, height, payload))
                save = self.save_dir
                if save is not None:
                    self.frame_seq += 1
                    Image.frombytes("RGBA", (width, height), payload).save(save / f"f{self.frame_seq:04d}.png")
                self.process.stdin.write(b'{"command":"presented"}\n')
                self.process.stdin.flush()
                self.queue.put(("frame", (width, height)))
            else:
                try:
                    msg = json.loads(payload)
                except Exception:
                    msg = {"raw": payload[:200].decode("utf-8", "replace")}
                self.events.append(msg)
                self.queue.put(("event", msg))

    def send(self, **kwargs):
        self.process.stdin.write((json.dumps(kwargs) + "\n").encode())
        self.process.stdin.flush()

    def eval(self, script, timeout=10.0):
        rid = getattr(self, "_rid", 0) + 1
        self._rid = rid
        self.send(command="evaluate", script=script, id=rid)
        deadline = time.time() + timeout
        while time.time() < deadline:
            for ev in list(self.events):
                if ev.get("event") == "result" and ev.get("id") == rid:
                    return ev.get("value")
            time.sleep(0.02)
        return {"timeout": True}

    def close(self):
        try:
            self.send(command="close")
        except Exception:
            pass
        time.sleep(0.2)
        self.process.kill()


def main():
    tokens, kit_css, kit_js = load_modules()
    html = build_html(tokens, kit_css, kit_js, build_data())
    workdir = Path(tempfile.mkdtemp(prefix="servo-probe-"))
    page = workdir / "probe.html"
    page.write_text(html, encoding="utf-8")
    out_dir = workdir / "frames"
    out_dir.mkdir(exist_ok=True)
    host = HostProc(HOST, workdir)
    host.save_dir = out_dir
    try:
        host.send(command="resize", width=560, height=1200, scale=2.0)
        host.send(command="load", url=page.as_uri())
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                kind, val = host.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            print("EV", kind, val if kind != "event" else json.dumps(val, ensure_ascii=False)[:200])
            if kind == "event" and val.get("event") in ("loaded", "ready"):
                break
        time.sleep(1.0)
        print("frames after load:", len(host.frames))
        info = host.eval(
            "(function(){var h=document.querySelector('.tree-body');"
            "var svgs=Array.from(document.querySelectorAll('.tree-body svg')).slice(0,12);"
            "return JSON.stringify({cls:h.className, n:svgs.length, "
            "icons:svgs.map(function(s){var r=s.getBoundingClientRect();"
            "return [s.getAttribute('data-kit-icon'), Math.round(r.left), Math.round(r.top), Math.round(r.width*10)/10, Math.round(r.height*10)/10, s.getAttribute('width'), s.getAttribute('height')];}), "
            "scrollTop:h.scrollTop, scrollHeight:h.scrollHeight, clientHeight:h.clientHeight});})()"
        )
        print("DOM0:", info)
        print("events so far:", json.dumps(host.events, ensure_ascii=False)[:600])

        # 保存初始最后一帧
        if host.frames:
            w, h, raw = host.frames[-1]
            Image.frombytes("RGBA", (w, h), raw).save(out_dir / "000_initial.png")
            print("saved initial", w, h)

        # 先 JS 滚到项目区，然后把鼠标悬停到项目行上（显示 more/compose 按钮）
        host.eval("document.querySelector('.tree-body').scrollTop = 260;")
        time.sleep(0.5)
        proj = host.eval(
            "(function(){var ps=Array.from(document.querySelectorAll('.list-item.project'));"
            "var el=ps.find(function(n){var r=n.getBoundingClientRect();return r.top>20&&r.bottom<540;});"
            "if(!el)return 'null';var r=el.getBoundingClientRect();"
            "return JSON.stringify([r.left, r.top, r.width, r.height, el.dataset.project]);})()"
        )
        print("PROJ RECT:", proj)
        l, t, w, h, pname = json.loads(proj)
        cx, cy = (l + w * 0.5) * 2.0, (t + h * 0.5) * 2.0
        host.send(command="focus", focused=True)
        host.send(command="move", x=cx, y=cy, movement=None)
        time.sleep(0.4)
        print("seq after hover:", host.frame_seq)
        print("TOOL VISIBLE:", host.eval(
            "(function(){var p=Array.from(document.querySelectorAll('.list-item.project')).find(function(n){return n.dataset.project===" + json.dumps(pname) + ";});"
            "return JSON.stringify(Array.from(p.querySelectorAll('svg')).map(function(s){var r=s.getBoundingClientRect();return [s.getAttribute('data-kit-icon'),Math.round(r.left),Math.round(r.top),Math.round(r.width),Math.round(r.height)];}));})()"
        ))
        for i in range(10):
            host.send(command="wheel", x=cx, y=cy, dx=0.0, dy=-24.0)
            time.sleep(0.05)
        time.sleep(0.5)
        print("seq after wheel:", host.frame_seq)
        host.send(command="move", x=cx, y=cy + 60.0, movement=None)
        time.sleep(0.3)
        host.send(command="move", x=cx, y=cy, movement=None)
        time.sleep(0.3)
        print("seq after moves:", host.frame_seq)
        print("total frames:", len(host.frames))
        print("frames dir:", out_dir)
        info2 = host.eval(
            "(function(){var h=document.querySelector('.tree-body');"
            "var svgs=Array.from(document.querySelectorAll('.tree-body svg')).slice(0,12);"
            "return JSON.stringify({cls:h.className, scrollTop:h.scrollTop, "
            "icons:svgs.map(function(s){var r=s.getBoundingClientRect();"
            "return [s.getAttribute('data-kit-icon'), Math.round(r.left), Math.round(r.top), Math.round(r.width*10)/10, Math.round(r.height*10)/10];})});})()"
        )
        print("DOM1:", info2)
    finally:
        host.close()
        print("workdir:", workdir)


if __name__ == "__main__":
    main()
