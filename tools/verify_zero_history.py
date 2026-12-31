"""在临时桌面实例中从 Servo 历史列表点击进入真实会话，覆盖清单变更与失败回滚。"""

import json
import time

from tools.eol_guard import write_text_keep_eol as write


def drive_history(app, root):
    from drifox_zero.loaders.live_source import _retry, _sources
    from plugins.extension_host.host import PluginHostService

    def wait(fn, label, timeout=12):
        start = time.monotonic()
        while not fn():
            if time.monotonic() - start > timeout:
                raise TimeoutError(label)
            yield 50

    directory = root / "plugins/qt_frontend"
    target = directory / "widgets/bottom_input_area.py"
    source = target.read_text(encoding="utf-8")
    host = PluginHostService.get_instance()
    while True:
        windows = {type(w).__name__: w for w in app.allWidgets() if w.isVisible()}
        tm, chat = windows.get("TabManagerWindow"), windows.get("OpenAIChatToolWindow")
        if tm and chat and getattr(chat, "backend", None) and target in _sources and host._plugin_watcher_started:
            if not host._watcher_suppressed():
                break
        yield 100
    panel = tm._tab_panel
    tm._update_shared_launcher()
    yield from wait(lambda: getattr(panel, "_history_page", None) is not None, "没有挂载历史列表")
    page = panel._history_page
    yield from wait(lambda: page._ready and page.isVisible() and page._frame_received, "等待历史页首帧")
    history = chat.history_manager
    sessions = {"zero-first": "第一次历史对话", "zero-second": "第二次历史对话"}
    for sid, title in sessions.items():
        history.save_session(
            title=title, session_id=sid, project=chat._current_project or "默认项目",
            messages=[{"role":"user","content":title},{"role":"assistant","content":f"已收到 {title}"}],
        )
        history.flush()
        assert history.get_session_by_session_id(sid)
    chat._notify_history_data_changed()
    page.refresh()
    switches = []

    def click(sid, stage):
        title = sessions[sid]
        js = """(() => {
            const b = [...document.querySelectorAll('.pick')].find(x => (x.getAttribute('aria-label') || x.title.split(' · ')[0]) === %s);
            if (!b) return false;
            b.click();
            return true;
        })()""" % json.dumps(title)
        fired = []
        for _ in range(60):
            page._view.page().runJavaScript(js, fired.append)
            yield from wait(lambda: bool(fired), "历史列表脚本无响应", 3)
            if fired.pop():
                break
            yield 100
        else:
            raise AssertionError(f"未找到历史条目 {title}")
        yield from wait(lambda: chat.backend.selected_session_id == sid, f"历史点击未切换 {stage} {sid}", 5)
        yield from wait(lambda: any(m.get("content") == f"已收到 {title}" for m in chat.backend.get_current_session().messages), "消息未恢复")
        assert page is panel._history_page and chat is tm.get_current_window()
        switches.append(stage)
        tm.grab().save(str(root / f"stage-history-{stage}.png"))
        print("history", switches, flush=True)

    yield from click("zero-first", "startup")
    from tools.verify_zero_components import invoke_tool

    def before_after():
        return (page is tm._tab_panel._history_page, page.isVisible(), tm._tab_panel._collapsed, tm._tab_panel.width(),
                tm._tab_panel.isVisible(), tm._tab_panel._history_host.isHidden(), tm._splitter.sizes(), tm._sidebar_splitter.sizes())

    before = before_after()
    preview = yield from invoke_tool(chat, "qt_preview", {"target": "frontend"})
    assert preview.success, preview.error
    result = yield from invoke_tool(chat, "qt_rebuild", {
        "target": "frontend",
        "generation": preview.data["revision"]["generation"],
        "frontend_generation": preview.data["frontend_generation"],
    })
    assert result.success, result.error
    panel = tm._tab_panel
    assert panel._history_page is page and page.isVisible(), (before, before_after())
    assert chat.backend.selected_session_id == "zero-first"
    write(target, source.replace("发送（Enter）", "历史切换验证"))
    yield from wait(lambda: chat.input_area.send_btn.toolTip() == "历史切换验证", "前端没有更新")
    yield from click("zero-second", "updated")
    write(target, source + "\ndef invalid(:\n")
    yield from wait(lambda: directory in _retry, "没有捕获错误修改")
    yield from click("zero-first", "rollback")
    write(target, source)
    yield from wait(lambda: directory not in _retry, "恢复源码")
    yield from click("zero-second", "restored")
    # 模拟随包插件的已加载模块和授权同时迁移，旧实例仍需可用。
    store = root / "plugins/storage_backend"
    loaded = store / "utils/history_manager.py"
    manifest = store / ".drifox-plugin/plugin.json"
    old = manifest.read_text(encoding="utf-8")
    changed = json.loads(old)
    changed["capabilities"] = []
    moved = loaded.with_suffix(".missing")
    from concurrent.futures import ThreadPoolExecutor
    from drifox_zero.capabilities.registry import CapabilityRegistry

    channel = CapabilityRegistry.get_instance().process_pool.channel

    def worker_state():
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(channel.call, "verify_history_state")
            while not future.done():
                app.processEvents()
                time.sleep(0.005)
            return future.result()

    previous = worker_state()
    assert previous["tracked"] and "storage.implementation.register" in previous["grants"], previous
    loaded.rename(moved)
    try:
        # 删除已跟踪的文件会保留旧模块，单独改名不再构成不兼容迁移。
        # 同路径放入改变模块初始化的有效源码，验证拒绝更新后旧界面仍能切换。
        # 添加已加载模块的 import 现已支持热替换，用模块级调用验证初始化变更。
        write(loaded, moved.read_text(encoding="utf-8") + "\ncopy.copy(())\n")
        write(manifest, json.dumps(changed, ensure_ascii=False))
        yield from wait(lambda: worker_state()["manifest_issue"], "没有捕获不兼容清单")
        retained = worker_state()
        assert retained["batch"] == previous["batch"] and retained["grants"] == previous["grants"], retained
        yield from click("zero-first", "migration")
    finally:
        moved.replace(loaded)
        write(manifest, old)
    yield from wait(
        lambda: not (state := worker_state())["retry"] and not state["manifest_issue"], "恢复服务清单"
    )
    yield from click("zero-second", "recovered")
    write(root / "result.json", json.dumps({"history":switches}) + "\n")
