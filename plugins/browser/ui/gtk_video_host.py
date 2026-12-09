"""发行版 Python 加载 WebKitGTK 4.1，使用 XEmbed 接收 Qt 提供的父窗口。"""

import ctypes
import json
import os
import sys
from urllib.parse import urlsplit


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}, ensure_ascii=True), flush=True)


def configure_decoders():
    # GStreamer 1.22 的 qtdemux/av1parse 组合可接受 B 站的分段却无法输出 AV1 帧。
    # 仅在有此问题的运行时让站点协商另一条码流，保留用户指定的解码器排序。
    gst = ctypes.CDLL("libgstreamer-1.0.so.0")
    version = [ctypes.c_uint() for _ in range(4)]
    gst.gst_version(*(ctypes.byref(v) for v in version))
    if (version[0].value, version[1].value) == (1, 22) and "GST_PLUGIN_FEATURE_RANK" not in os.environ:
        os.environ["GST_PLUGIN_FEATURE_RANK"] = "av1dec:NONE,av1parse:NONE"


def main():
    try:
        configure_decoders()
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("WebKit2", "4.1")
        from gi.repository import GLib, Gtk, WebKit2
    except (ImportError, OSError, ValueError) as exc:
        print(f"缺少 WebKitGTK 4.1 或 Python GI 绑定：{exc}", file=sys.stderr)
        return 1

    parent = Gtk.Plug.new(int(sys.argv[1]))
    web = WebKit2.WebView.new_with_context(WebKit2.WebContext.new_ephemeral())
    settings = web.get_settings()
    settings.set_property("enable-mediasource", True)
    parent.add(web)
    parent.show_all()

    def policy(view, decision, kind):
        if kind == WebKit2.PolicyDecisionType.RESPONSE:
            if not decision.is_main_frame_main_resource():
                return False
            url = decision.get_request().get_uri()
            parsed = urlsplit(url)
            if parsed.scheme in ("http", "https"):
                if parsed.hostname in ("www.bilibili.com", "bilibili.com", "m.bilibili.com") and parsed.path.startswith(("/video/", "/bangumi/play/")):
                    return False
                emit("navigate", url=url)
            decision.ignore()
            return True
        if kind in (WebKit2.PolicyDecisionType.NAVIGATION_ACTION, WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION):
            url = decision.get_navigation_action().get_request().get_uri()
            if url == "about:blank":
                return False
            if urlsplit(url).scheme not in ("http", "https"):
                decision.ignore()
                return True
            if kind == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
                emit("popup", url=url)
                decision.ignore()
                return True
        return False

    failed = False

    def changed(view, event):
        nonlocal failed
        url = view.get_uri() or ""
        if event == WebKit2.LoadEvent.STARTED:
            failed = False
            emit("started", url=url)
        elif event == WebKit2.LoadEvent.FINISHED and not failed:
            emit("history", can_back=view.can_go_back(), can_forward=view.can_go_forward())
            emit("loaded", url=url)

    def load_failed(view, event, url, error):
        nonlocal failed
        failed = True
        if view.get_uri() == url:
            emit("error", value=error.message)
        return False

    web.connect("decide-policy", policy)
    web.connect("load-changed", changed)
    web.connect("load-failed", load_failed)
    web.connect("notify::title", lambda view, _: emit("title", value=view.get_title() or ""))
    web.connect("web-process-terminated", lambda view, reason: emit("error", value=f"WebKit 网页进程已终止（{reason.value_nick}）"))
    web.connect("permission-request", lambda view, request: (request.deny(), True)[1])
    parent.connect("destroy", lambda *_: Gtk.main_quit())

    def js_finished(view, result, request_id):
        try:
            value = view.evaluate_javascript_finish(result)
            encoded = value.to_json(0) if value is not None else None
            data = json.loads(encoded) if encoded else None
        except (GLib.Error, ValueError):
            data = None
        emit("result", id=request_id, value=data)

    def command(cmd):
        op = cmd["op"]
        if op == "load":
            web.load_uri(cmd["url"])
        elif op == "js":
            request_id = cmd.get("id", 0)
            web.evaluate_javascript(cmd["source"], -1, None, None, None, js_finished if request_id else None, request_id)
        elif op == "zoom":
            web.set_zoom_level(cmd["factor"])
        elif op == "back":
            web.go_back()
        elif op == "forward":
            web.go_forward()
        elif op == "reload":
            web.reload()
        elif op == "focus":
            web.grab_focus()
        elif op == "resize":
            scale = max(1, parent.get_scale_factor())
            parent.resize(max(1, cmd["width"] // scale), max(1, cmd["height"] // scale))
        elif op == "visible":
            parent.set_visible(cmd["value"])

    buffer = bytearray()

    def read_input(fd, condition):
        chunk = os.read(fd, 65536)
        if not chunk:
            Gtk.main_quit()
            return False
        buffer.extend(chunk)
        while b"\n" in buffer:
            line, _, tail = buffer.partition(b"\n")
            buffer[:] = tail
            command(json.loads(line))
        return True

    GLib.io_add_watch(0, GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP, read_input)
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
