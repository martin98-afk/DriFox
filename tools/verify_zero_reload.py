"""在临时分发目录中启动实际桌面入口，通过文件监听器验证原窗口的热更新。

运行 .venv/bin/python tools/verify_zero_reload.py [--stream | --handoff | --stress | --history | --subagent | --mailbox | --team-mail | --team | --context] [--artifacts 输出目录]。
--stream 通过本机测试模型同时验证桌面与 IM 的实际消息投递。
--handoff 在同一个临时用户目录里由 Qt、独立 JS 子进程、HTTP 客户端依次续聊，再由 Qt 恢复。
--history 在真实的侧栏点选会话，检查文件变更和异常回滚后仍然能切换。
--team 验证团队管理、任务与看板、并发权限审批、模板和解散。
--team-mail 连续启动两次，验证团队来信、会话跳转、界面热重载与历史恢复。
--context 在流式请求中调小窗口和阈值，检查同一轮的摘要、工具配对和用量圆环。
--stress 测量 20 次大模块更新的界面延迟与心跳，另执行 50 次有效布局更新和 10 次回滚。
不会写入开发工作树、载入用户配置或操作系统桌面。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path


def verify(
    artifacts: Path | None = None,
    *,
    zero_desktop: bool = False,
    zero_preview: bool = False,
    stream: bool = False,
    stress: bool = False,
    history: bool = False,
    handoff: bool = False,
    subagent: bool = False,
    mailbox: bool = False,
    team_mail: bool = False,
    team: bool = False,
    context: bool = False,
    backend_python: str = "",
    scenario=None,
    scenario_timeout: int = 65,
    scenario_servo: bool = False,
    scenario_canvas: str = "default",
    scenario_restart: bool = False,
    application_root: Path | None = None,
):
    if zero_preview and (not scenario or zero_desktop):
        raise ValueError("隔离预览仅用于独立的空配置验收")
    if sum((stream, stress, history, handoff, subagent, mailbox, team_mail, team, context, scenario is not None)) > 1:
        raise ValueError("不同场景需要分别验证")
    stream = stream or handoff or subagent or mailbox or team_mail or team or context
    project = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="drifox-zero-") as directory, ExitStack() as stack:
        root = Path(directory).resolve()
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".git", "node_modules", ".pytest_cache")
        application = application_root or project
        shutil.copytree(application / "plugins", root / "plugins", ignore=ignore)
        # 离屏子进程不能依赖当前环境碰巧安装的可编辑包。性能快照仅含入口和插件，
        # 缺少的运行时源码从同一个项目补齐，保证两组使用相同的依赖。
        for relative in ("drifox-zero/drifox_zero", "drifox_coding", "fox-runtime/src/fox_runtime"):
            package = application / relative
            if not package.is_dir():
                package = project / relative
            shutil.copytree(package, root / package.name, ignore=ignore)
        shutil.copy2(application / "main.py", root / "main.py")
        for file in ("tools/eol_guard.py", "tools/verify_zero_reload.py"):
            (root / file).parent.mkdir(exist_ok=True)
            shutil.copy2(project / file, root / file)
        if (project / "native/bin").is_dir():
            (root / "native").mkdir()
            try:
                (root / "native/bin").symlink_to(project / "native/bin", target_is_directory=True)
            except OSError:
                # 不支持创建目录链接的平台使用现有的离屏渲染降级路径。
                pass
        for path in ("home", "data", "observer"):
            (root / path).mkdir()
        from tools.eol_guard import write_text_keep_eol

        if stream or history or scenario is not None:
            shutil.copy2(project / "tools/verify_zero_components.py", root / "tools")
            entry = root / "main.py"
            write_text_keep_eol(entry, entry.read_text().replace(
                '            return launch("backend", channel)',
                '            from tools.verify_zero_components import install_backend_probe\n'
                '            install_backend_probe()\n'
                '            return launch("backend", channel)',
            ))
        if scenario is not None:
            # 调用方只在临时副本布置模型连接、项目样本和事件循环中的验收步骤。
            stack.enter_context(scenario(project, root))
        elif history:
            shutil.copy2(project / "tools/verify_zero_history.py", root / "tools")
            shutil.copy2(project / "tools/verify_zero_components.py", root / "tools")
        elif stream:
            from tools.verify_zero_stream import loopback

            stack.enter_context(
                loopback(
                    project, root, handoff=handoff, subagent=subagent, mailbox=mailbox, team_mail=team_mail,
                    team=team, context=context
                )
            )
        else:
            from tools.verify_zero_services import prepare_consumer

            prepare_consumer(project, root)

        # 保留 main.py 的参数、分配器重启和正常的 Qt 事件循环。
        write_text_keep_eol(
            root / "observer/sitecustomize.py",
            (
                "import os, sys\n"
                'if os.path.basename(sys.argv[0]) == "main.py" and sys.argv[1:] in ([], ["--zero-desktop"], ["--zero-preview"]):\n'
                "    from tools.verify_zero_reload import _observe\n"
                f"    _observe(stream={stream!r}, stress={stress!r}, history={history!r}, "
                f"scenario={scenario is not None!r}, timeout={scenario_timeout!r})\n"
            ),
        )
        env = {
            **{
                k: v
                for k, v in os.environ.items()
                if k.upper()
                in {
                    "PATH",
                    "SYSTEMROOT",
                    "WINDIR",
                    "COMSPEC",
                    "PATHEXT",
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
            },
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
            "NO_PROXY": "localhost,127.0.0.1,::1",
            "QT_QPA_PLATFORM": "offscreen",
            "HOME": str(root / "home"),
            "USERPROFILE": str(root / "home"),
            "DRIFOX_DATA_DIR": str(root / "data"),
            "DRIFOX_NO_CODEBUDDY_REFRESH": "1",
            "DRIFOX_SERVO_SWEEP": "0",
            "PYTHONPATH": os.pathsep.join((str(root / "observer"), str(root))),
            "PYTHONUNBUFFERED": "1",
            "PYTHONUTF8": "1",
        }
        if (
            (history or mailbox or scenario_servo)
            and sys.platform == "win32"
            and not (root / "native/bin").exists()
            and not (root / "native/servo-host/target/release/drifox-servo-host.exe").is_file()
        ):
            # 未开开发者模式时不能创建目录符号链接。沿用本仓库的 Servo，数据仍写测试目录。
            servo = project / "native/bin/drifox-servo-host.exe"
            if servo.is_file():
                env["DRIFOX_SERVO_HOST"] = str(servo)
        if scenario_canvas == "portable":
            env.update(DRIFOX_SERVO_SHARED_CANVAS="1", DRIFOX_CANVAS_GL_READ="1")
        elif scenario_canvas == "off":
            env["DRIFOX_SERVO_SHARED_CANVAS"] = "0"
        command = [sys.executable, "main.py"]
        if zero_preview:
            command.append("--zero-preview")
        elif zero_desktop:
            command.append("--zero-desktop")
        if scenario:
            env["DRIFOX_VERIFY_START_NS"] = str(time.perf_counter_ns())
        run = subprocess.run(
            command,
            env=env,
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=scenario_timeout + 20 if scenario is not None else (180 if stress else 85),
        )
        result = root / "result.json"
        if (handoff or mailbox or team_mail or scenario_restart) and result.exists() and not run.returncode:
            if handoff:
                from tools.verify_zero_stream import resume_in_js

                resume_in_js(project, root, env, backend_python or sys.executable)
                result.rename(root / "handoff.json")
            else:
                result.rename(root / "mailbox-first.json")
            run = subprocess.run(
                command, env=env, cwd=root, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, errors="replace", timeout=85,
            )
        if artifacts:
            artifacts.mkdir(parents=True, exist_ok=True)
            for log in root.rglob("all.log"):
                shutil.copy2(log, artifacts / "all.log")
            for image in root.glob("stage-*.png"):
                shutil.copy2(image, artifacts / image.name)
            if result.exists():
                shutil.copy2(result, artifacts / result.name)
        if run.returncode or not result.is_file():
            raise AssertionError(f"桌面验收未完成，进程退出码 {run.returncode}\n{run.stdout[-4500:]}")
        return json.loads(result.read_bytes())


def _observe(*, stream=False, stress=False, history=False, scenario=False, timeout=65):
    # 只有临时副本可以修改源码。此函数不从运行中的用户实例调用。
    root = Path.cwd().resolve()
    assert root.name.startswith("drifox-zero-") and (root / "observer/sitecustomize.py").is_file()
    assert Path(__file__).resolve().parent.parent == root and os.environ["QT_QPA_PLATFORM"] == "offscreen"
    monitoring = sys.monitoring
    observer = 4

    def start(code, offset):
        if code.co_name != "_show_popup" or not code.co_filename.endswith("desktop.py"):
            return
        monitoring.set_events(observer, 0)
        monitoring.free_tool_id(observer)
        from PyQt5.QtCore import QTimer
        from PyQt5.QtWidgets import QApplication

        app = QApplication.instance()
        assert app.platformName() == "offscreen"
        deadline = time.monotonic() + (timeout if scenario else (165 if stress else 65))
        if scenario:
            from tools.verify_zero_scenario import drive

            steps = drive(app, root)
        elif history:
            from tools.verify_zero_history import drive_history

            steps = drive_history(app, root)
        elif stream:
            from tools.verify_zero_stream import drive_stream

            steps = drive_stream(app, root)
        else:
            steps = _drive(app, root, stress=stress)

        def advance():
            import traceback

            try:
                if time.monotonic() > deadline:
                    raise TimeoutError("等待主窗口或热更新超时")
                delay = next(steps)
            except StopIteration:
                app.quit()
            except BaseException:
                traceback.print_exc()
                app.quit()
            else:
                QTimer.singleShot(delay, advance)

        QTimer.singleShot(100, advance)

    monitoring.use_tool_id(observer, "drifox-zero UI regression")
    monitoring.register_callback(observer, monitoring.events.PY_START, start)
    monitoring.set_events(observer, monitoring.events.PY_START)


def _drive(app, root, *, stress=False):
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.loaders.live_source import _retry, _sources
    from PyQt5 import sip
    from PyQt5.QtWidgets import QPushButton, QWidget

    from plugins.extension_host.host import PluginHostService
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from tools.eol_guard import write_text_keep_eol

    directory = root / "plugins/qt_frontend"
    target = directory / "widgets/bottom_input_area.py"
    source = target.read_text(encoding="utf-8")
    paint_file = directory / "widgets/stop_button.py"
    paint_source = paint_file.read_text(encoding="utf-8")
    toolbar_file = directory / "widgets/modules/bottom_toolbar_module.py"
    toolbar_source = toolbar_file.read_text(encoding="utf-8")
    card_file = directory / "widgets/modules/input_card_module.py"
    card_source = card_file.read_text(encoding="utf-8")
    registry = CapabilityRegistry.get_instance()
    startup_edit = None
    startup_tip = "启动期间保存"
    while True:
        windows = {type(w).__name__: w for w in app.allWidgets() if w.isVisible()}
        tm, chat = windows.get("TabManagerWindow"), windows.get("OpenAIChatToolWindow")
        im = registry._service_scopes.get("system-im")
        if startup_edit is None and tm and chat and getattr(chat, "input_area", None):
            # 首窗可用时，后台文件监听可能尚未完成注册。这里不能等监听器就绪再写。
            host = PluginHostService.get_instance()
            early_input = chat.input_area
            assert early_input.send_btn.toolTip() == "发送（Enter）"
            startup_edit = {
                "watcher_started": bool(host._plugin_watcher_started),
                "tracked": target in _sources,
                "suppressed": host._watcher_suppressed(),
            }
            print("DriFox Zero startup", startup_edit, flush=True)
            write_text_keep_eol(target, source.replace("发送（Enter）", startup_tip))
        if (
            tm
            and chat
            and getattr(chat, "backend", None)
            and im
            and not im.closed
            and target in _sources
            and PluginHostService.get_instance()._plugin_watcher_started
            and not PluginHostService.get_instance()._watcher_suppressed()
        ):
            break
        yield 150
    for _ in range(120):
        if early_input.send_btn.toolTip() == startup_tip:
            break
        yield 50
    assert early_input.send_btn.toolTip() == startup_tip, "启动期间保存的界面修改未到达首窗"
    assert chat.input_area is early_input and directory not in _retry
    startup_edit["applied"] = True
    write_text_keep_eol(target, source)
    while early_input.send_btn.toolTip() != "发送（Enter）":
        yield 50
    manager = PluginManager.get_instance()
    blocked = [p.name for p in manager.list_plugins() if getattr(p, "load_blocked", False)]
    assert not blocked, blocked
    ui_services = (
        "service.history-manager:history",
        "service.system-subagent:subagent_session",
        "service.worktree-manager:worktree",
    )
    # 首窗和监听器就绪时，分帧装载的 UI 插件可能还没发布完服务。
    for _ in range(120):
        if all(registry.has(cid, "ui") for cid in ui_services):
            break
        yield 50
    frontend = registry.build_pool(surface="ui", host=chat, plugin="qt_frontend")
    handles = frontend.require(*ui_services)
    assert chat._history_service() is not None and chat._worktree_service() is not None
    box, backend = chat.input_area, chat.backend
    sessions, session = backend.session_manager, backend.selected_session_id
    strip, card = chat._bottom_toolbar_strip, chat._input_card
    original_tip = strip.statusTip()
    inner = strip.findChild(QWidget, "toolbarInner")
    original_style = inner.styleSheet()
    model, capsule = chat._model_btn_container, chat._toolbar_capsule
    button_id = "liveToolbarButton"

    def live_button():
        buttons = inner.findChildren(QPushButton, button_id)
        assert len(buttons) <= 1
        return buttons[0] if buttons else None

    assert inner.layout().spacing() == 2
    assert strip.layout().spacing() == 8 and card.layout().contentsMargins().left() == 8
    modules = dict(chat._mounted_ui_modules)
    assert {"input_card", "bottom_toolbar", "chat_area"} <= modules.keys()
    assert session
    box.insertPlainText("drifox-zero 草稿")
    callbacks = []
    box.draftTextChanged.connect(callbacks.append)
    position = box.textCursor().position()
    report = {"plugins": len(manager.list_plugins()), "services": len(registry._entries), "stages": []}

    report["startup_edit"] = startup_edit

    def painted(color):
        marker = "        return start, end"
        assert paint_source.count(marker) == 1
        return paint_source.replace(marker, f'        return QColor("{color}"), QColor("{color}")')

    def snapshot(tag):
        from PyQt5.QtCore import QPoint

        assert tm.isVisible() and chat.isVisible() and chat.input_area is box
        assert chat.backend is backend and backend.session_manager is sessions and backend.selected_session_id == session
        assert registry._service_scopes.get("system-im") is im and not im.closed
        assert all(frontend[cid] is handle for cid, handle in handles.items())
        assert chat._history_service().pages() == handles[ui_services[0]]("pages")
        assert box.toPlainText() == "drifox-zero 草稿" and position == box.textCursor().position()
        assert box.document().isUndoAvailable() and not callbacks
        assert chat._bottom_toolbar_strip is strip and chat._input_card is card
        assert chat._mounted_ui_modules == modules
        frame = tm.grab()
        assert frame.save(str(root / f"stage-{tag}.png"))
        stage = {"name": tag, "height": box.height(), "width": box._agent_combo.width(), "tip": box.send_btn.toolTip()}
        # 读同一张窗口截图上箭头左侧的圆形背景，不能以 QSS 或主题变量代替真实像素。
        send = box.send_btn
        point = send.mapTo(tm, QPoint(send.width() // 4, send.height() // 2))
        dpr = frame.devicePixelRatio()
        stage["send_color"] = frame.toImage().pixelColor(round(point.x() * dpr), round(point.y() * dpr)).name()
        assert strip.findChild(QWidget, "toolbarInner") is inner
        stage.update(spacing=strip.layout().spacing(), margin=card.layout().contentsMargins().left())
        assert chat._model_btn_container is model and chat._toolbar_capsule is capsule
        assert inner.layout().indexOf(model) == 0
        assert inner.layout().indexOf(capsule) == inner.layout().count() - 1
        stage.update(inner_spacing=inner.layout().spacing(), toolbar_style="#daf3e7" in inner.styleSheet())
        stage["button"] = live_button().text() if live_button() else None
        print("DriFox Zero", stage, flush=True)
        report["stages"].append(stage)

    def version(tip, height):
        result = source.replace("发送（Enter）", tip)
        result = result.replace("输入消息，按 @ 引用项目文件", "输入区已更新")
        result = result.replace(
            "new_height = max(44, min(300, content_height))", f"new_height = max({height}, min(300, content_height))"
        )
        result = result.replace(
            "self._agent_combo.setFixedSize(75, 28)", f"self._agent_combo.setFixedSize({height + 60}, 32)"
        )
        return result

    def apply(text, tip, tag, color):
        started = time.monotonic()
        write_text_keep_eol(target, text)
        while box.send_btn.toolTip() != tip:
            yield 50
        elapsed = round((time.monotonic() - started) * 1000)
        yield 50
        snapshot(tag)
        report["stages"][-1]["observed_ms"] = elapsed
        assert report["stages"][-1]["send_color"] == color
        assert directory not in _retry

    def change_modules(restore=False):
        toolbar = (
            toolbar_source
            if restore
            else toolbar_source.replace(
                "strip_layout.setSpacing(8)",
                'strip_layout.setSpacing(14)\n        host._bottom_toolbar_strip.setStatusTip("热更新")',
            )
        )
        if not restore:
            toolbar = toolbar.replace("toolbar_layout.setSpacing(2)", "toolbar_layout.setSpacing(6)")
            toolbar = toolbar.replace("background: transparent;", "background: #daf3e7; border-radius: 12px;", 1)
            toolbar = toolbar.replace(
                "from PyQt5.QtCore import QTimer",
                "from PyQt5.QtCore import QTimer\nfrom PyQt5.QtWidgets import QPushButton",
            )
            toolbar = toolbar.replace(
                "class BottomToolbarModule(",
                '_LIVE_BUTTON_TEXT = "热更新"\n\nclass BottomToolbarModule(',
            ).replace(
                "    def compose_toolbar(",
                """    def _create_live_button(self, row):
        return QPushButton(_LIVE_BUTTON_TEXT, row.parentWidget())

    def compose_toolbar(""",
            )
            toolbar = toolbar.replace(
                "        row.addStretch(1)",
                """        row.addStretch(1)
        button = self._create_live_button(row)
        button.setObjectName("liveToolbarButton")
        button.setFixedSize(72, 26)
        button.setStyleSheet("background: #17613e; color: white; border-radius: 9px; font-size: 13px")
        button.clicked.connect(lambda: host.setProperty("zeroClicks", (host.property("zeroClicks") or 0) + 1))
        row.addWidget(button)""",
            )
        content = (
            card_source
            if restore
            else card_source.replace(
                "card_layout.setContentsMargins(8, 8, 8, 8)", "card_layout.setContentsMargins(28, 12, 28, 12)"
            )
        )
        write_text_keep_eol(toolbar_file, toolbar)
        write_text_keep_eol(card_file, content)
        if restore:
            # 上一批还有一个坏文件。先确认这两份布局修改也不能越过它单独提交。
            while not {toolbar_file, card_file} <= _retry.get(directory, set()):
                yield 50
            assert strip.layout().spacing() == 14 and card.layout().contentsMargins().left() == 28
            return
        expected = (14, 28, "热更新")
        while (strip.layout().spacing(), card.layout().contentsMargins().left(), strip.statusTip()) != expected:
            yield 50

    yield 450
    snapshot("original")
    # 单改默认提示也须刷新已有编辑框，不能依赖同时修改高度、主题或工具栏。
    default_hint = "输入消息，按 @ 引用项目文件"
    # 慢启动时空编辑框可能已轮播过提示。先恢复默认提示，再验证同一控件上的两次热更新。
    box._input_tip = ""
    box._fit_input_tip()
    assert box.placeholderText() == default_hint
    for text in ("当前窗口的提示", default_hint):
        write_text_keep_eol(target, source.replace(default_hint, text))
        for _ in range(90):
            if box.placeholderText() == text:
                break
            yield 50
        assert box.placeholderText() == text, (box.placeholderText(), text)
        assert chat.input_area is box and box.toPlainText() == "drifox-zero 草稿"
        assert box.textCursor().position() == position and not callbacks
    report["live_placeholder"] = True
    if stress:
        yield from _stress_input_reload(box, target, source, report)
    yield from change_modules()
    snapshot("modules")
    assert inner.layout().spacing() == 6 and "#daf3e7" in inner.styleSheet()
    module = sys.modules[type(modules["bottom_toolbar"]).__module__]
    assert module.QPushButton is QPushButton
    assert module._LIVE_BUTTON_TEXT == "热更新" and callable(modules["bottom_toolbar"]._create_live_button)
    button = live_button()
    assert button and button.text() == "热更新"
    # 第二次保存仅改辅助方法使用的模块常量。排列方法和挂载点的源码均不变。
    relabeled = toolbar_file.read_text(encoding="utf-8").replace(
        '_LIVE_BUTTON_TEXT = "热更新"', '_LIVE_BUTTON_TEXT = "写消息"'
    )
    write_text_keep_eol(toolbar_file, relabeled)
    for _ in range(90):
        if live_button() is not button and live_button() and live_button().text() == "写消息":
            break
        yield 50
    assert live_button() is not button and live_button().text() == "写消息"
    yield 60
    assert sip.isdeleted(button)
    snapshot("label")
    button = live_button()
    assert button and button.isVisible() and inner.layout().indexOf(button) == 2
    button.click()
    assert chat.property("zeroClicks") == 1
    if stress:
        del button
        yield from _stress_toolbar(app, chat, toolbar_file, relabeled, live_button, report)
        button = live_button()
    # 让候选布局在创建新控件后报错，旧控件及其信号必须完整保留。
    valid_row = toolbar_file.read_text(encoding="utf-8")
    broken_row = valid_row.replace(
        "row.addWidget(button)", 'row.addWidget(button)\n        raise ValueError("布局错误")'
    )
    write_text_keep_eol(toolbar_file, broken_row)
    while directory not in _retry:
        yield 50
    assert live_button() is button and button.isVisible()

    def warnings():
        return [w for w in app.allWidgets() if w.isVisible() and w.property("reloadPlugin") == "qt_frontend"]

    for _ in range(60):
        if warnings():
            break
        yield 25
    assert len(warnings()) == 1, manager.runtime_snapshot("qt_frontend")
    assert "旧版" in warnings()[0].contentLabel.text()
    report["reload_warning"] = warnings()[0].titleLabel.text()
    button.click()
    assert chat.property("zeroClicks") == 2 + report.get("stress", {}).get("clicks", 0)
    snapshot("row-error")
    write_text_keep_eol(toolbar_file, valid_row)
    while directory in _retry:
        yield 50
    for _ in range(60):
        if not warnings():
            break
        yield 25
    assert not warnings()
    assert live_button() is button
    write_text_keep_eol(paint_file, painted("#f26c34"))
    while box.send_btn._get_bg_colors()[0].name() != "#f26c34":
        yield 50
    yield from apply(version("第一版", 61), "第一版", "first", "#f26c34")
    assert box.height() == 61 and box._agent_combo.width() == 121
    assert box.placeholderText() == "输入区已更新"
    write_text_keep_eol(target, source + "\nif !\n")
    while directory not in _retry:
        yield 50
    write_text_keep_eol(paint_file, painted("#6a45de"))
    while paint_file not in _retry.get(directory, set()):
        yield 50
    snapshot("syntax-error")
    assert box.send_btn.toolTip() == "第一版" and report["stages"][-1]["send_color"] == "#f26c34"
    yield from apply(version("第二版", 72), "第二版", "second", "#6a45de")
    assert box.height() == 72 and box._agent_combo.width() == 132
    broken = version("坏回调", 82).replace(
        "        self.refresh_style()\n        self._apply_send_btn_style()",
        '        self._apply_send_btn_style()\n        raise ValueError("刷新失败")',
        1,
    )
    assert 'raise ValueError("刷新失败")' in broken
    write_text_keep_eol(target, broken)
    while directory not in _retry:
        yield 50
    write_text_keep_eol(paint_file, painted("#ff0044"))
    while paint_file not in _retry.get(directory, set()):
        yield 50
    snapshot("callback-error")
    assert box.send_btn.toolTip() == "第二版" and report["stages"][-1]["send_color"] == "#6a45de"
    write_text_keep_eol(paint_file, paint_source)
    yield from change_modules(restore=True)
    yield from apply(source, "发送（Enter）", "restored", report["stages"][0]["send_color"])
    assert box.height() == report["stages"][0]["height"] and box._agent_combo.width() == report["stages"][0]["width"]
    assert strip.layout().spacing() == 8 and card.layout().contentsMargins().left() == 8
    assert strip.statusTip() == original_tip
    assert inner.layout().spacing() == 2 and inner.styleSheet() == original_style
    assert not live_button() and sip.isdeleted(button) and inner.layout().count() == 3
    assert "QPushButton" not in vars(module) and "_LIVE_BUTTON_TEXT" not in vars(module)
    assert not hasattr(modules["bottom_toolbar"], "_create_live_button")
    report["button_clicks"] = chat.property("zeroClicks")
    assert box.placeholderText() == "输入消息，按 @ 引用项目文件"
    # 直接撤销重载前的编辑，避免 Qt 合并连续键入，误判为两次不同的编辑操作。
    box.undo()
    assert box.toPlainText() == ""
    box.redo()
    assert box.toPlainText() == "drifox-zero 草稿"
    callbacks.clear()
    box.insertPlainText("。")
    assert len(callbacks) == 1 and box.toPlainText() == "drifox-zero 草稿。"
    yield from _drive_sidebar(root, tm, chat, report)
    yield from _drive_settings(root, chat, report)
    from tools.verify_zero_services import drive_services

    yield from drive_services(root, chat, registry, report)
    assert chat.input_area is box and chat.backend is backend and backend.selected_session_id == session
    assert registry._service_scopes.get("system-im") is im and not im.closed
    report["state_preserved"] = True
    write_text_keep_eol(root / "result.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _stress_input_reload(box, target, source, report):
    """大模块连续等长保存，分别测量可见更新延迟和每次更新期间的最大 Qt 心跳间隔。"""
    from statistics import median

    from PyQt5.QtCore import QTimer, Qt

    from tools.eol_guard import write_text_keep_eol

    from drifox_zero.loaders.live_source import reload_status

    tip = box.send_btn.toolTip()
    assert tip == "发送（Enter）"
    samples, stalls, ticks = [], [], []
    idle, commits, prepared = [], [], 0
    timer = QTimer()
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.timeout.connect(lambda: ticks.append(time.perf_counter()))
    timer.start(2)
    try:
        # 相同的计时器和窗口，先观察不写文件时的调度抖动。每个样本保留该窗口内最长的间隔。
        for _ in range(20):
            ticks[:] = [time.perf_counter()]
            yield 100
            ticks.append(time.perf_counter())
            idle.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
        generation = reload_status("qt_frontend").get("generation", 0)
        for index in range(20):
            label = tip if index == 19 else f"发送（Tag{index:02}）"
            ticks[:] = [time.perf_counter()]
            write_text_keep_eol(target, source.replace(tip, label))
            while box.send_btn.toolTip() != label:
                yield 5
            ticks.append(time.perf_counter())
            samples.append((ticks[-1] - ticks[0]) * 1000)
            stalls.append(max(b - a for a, b in zip(ticks, ticks[1:])) * 1000)
            receipt = reload_status("qt_frontend")
            assert receipt["state"] == "committed" and receipt["generation"] > generation, receipt
            generation = receipt["generation"]
            # 旧版回执仅有状态和代号，缺失指标留空，不能把未采集的提交耗时当成零。
            if "elapsed_ms" in receipt:
                commits.append(receipt["elapsed_ms"])
            prepared += int(receipt.get("prepared", 0) > 0)
            yield 25
    finally:
        timer.stop()
    report["input_reload"] = {
        "edits": len(samples),
        "median_ms": round(median(samples), 2),
        "p95_ms": round(sorted(samples)[18], 2),
        "prepared_edits": prepared if len(commits) == len(samples) else None,
        "median_commit_ms": round(median(commits), 2) if len(commits) == len(samples) else None,
        "p95_commit_ms": round(sorted(commits)[18], 2) if len(commits) == len(samples) else None,
        "max_commit_ms": round(max(commits), 2) if len(commits) == len(samples) else None,
        "idle_100ms_p95_gap_ms": round(sorted(idle)[18], 2),
        "idle_100ms_max_gap_ms": round(max(idle), 2),
        "median_gap_ms": round(median(stalls), 2),
        "p95_gap_ms": round(sorted(stalls)[18], 2),
        "max_gap_ms": round(max(stalls), 2),
    }


def _stress_toolbar(app, chat, source_file, source, live_button, report):
    """连续改动同一行，验证信号不累积、旧按钮能被释放，并保留对话。"""
    import gc
    import statistics
    import weakref

    import psutil
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.loaders.live_source import _retry
    from PyQt5 import sip

    from tools.eol_guard import write_text_keep_eol

    process = psutil.Process()
    registry = CapabilityRegistry.get_instance()
    im = registry._service_scopes["system-im"]
    directory = source_file.parents[2]
    box, backend = chat.input_area, chat.backend
    session, draft = backend.selected_session_id, box.toPlainText()
    initial = chat.property("zeroClicks")
    button = live_button()
    delays, retired, samples = [], [], []
    rollbacks = 0
    for i in range(50):
        label = "写消息" if i == 49 else f"改{i:02d}"
        changed = source.replace('_LIVE_BUTTON_TEXT = "写消息"', f'_LIVE_BUTTON_TEXT = "{label}"')
        if i % 5 == 1:
            write_text_keep_eol(
                source_file,
                changed.replace("row.addWidget(button)", 'row.addWidget(button)\n        raise ValueError("布局错误")'),
            )
            while directory not in _retry:
                yield 15
            assert live_button() is button and button.isVisible()
            rollbacks += 1
        retired.append(weakref.ref(button))
        started = time.monotonic()
        write_text_keep_eol(source_file, changed)
        while live_button() is button or not live_button() or live_button().text() != label:
            yield 10
        delays.append(round((time.monotonic() - started) * 1000))
        yield 30
        assert sip.isdeleted(button) and directory not in _retry
        button = live_button()
        button.click()
        assert chat.property("zeroClicks") == initial + i + 1
        assert chat.input_area is box and box.toPlainText() == draft
        assert chat.backend is backend and backend.selected_session_id == session
        assert registry._service_scopes.get("system-im") is im and not im.closed
        if (i + 1) % 10 == 0:
            gc.collect()
            samples.append(
                dict(
                    edits=i + 1,
                    retained=sum(ref() is not None for ref in retired),
                    widgets=len(app.allWidgets()),
                    rss_mib=round(process.memory_info().rss / 2**20, 1),
                )
            )
    assert samples[-1]["retained"] == 0
    report["stress"] = dict(
        valid=len(delays),
        rollbacks=rollbacks,
        clicks=chat.property("zeroClicks") - initial,
        samples=samples,
        median_ms=statistics.median(delays),
        p95_ms=sorted(delays)[47],
        max_ms=max(delays),
    )


def _drive_sidebar(root, tm, chat, report):
    """原位更新侧栏已有的标签、悬停提示和已连接的普通 Python 槽。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QWidget

    from drifox_zero.loaders.live_source import _retry

    from plugins.qt_frontend.widgets.simple_hover_tooltip import get_hover_filter
    from tools.eol_guard import write_text_keep_eol

    directory = root / "plugins/qt_frontend"
    target = directory / "widgets/tab_panel.py"
    source = target.read_text(encoding="utf-8")
    panel = tm._tab_panel
    row, title, button = panel._new_chat_row, panel._new_chat_label, panel._history_search_btn
    slot = type(panel)._open_history_search
    old_code = slot.__code__
    tooltip = get_hover_filter(row)
    states = report["sidebar"] = []
    original_style = title.styleSheet()

    def click_window():
        # 从离屏顶层窗口分派，直接 button.click() 会绕过整窗遮罩、模态和鼠标抓取。
        box = chat.input_area
        box.clearFocus()
        for target in (button, box.viewport()):
            pos = target.mapTo(tm, target.rect().center())
            assert tm.childAt(pos) is target
            QTest.mouseClick(tm.windowHandle(), Qt.LeftButton, pos=pos)
        assert box.hasFocus()

    def capture(name):
        assert tm._tab_panel is panel and row is panel._new_chat_row
        assert title is panel._new_chat_label and button is panel._history_search_btn
        assert title.isVisible() and button.isVisible() and button.isEnabled()
        assert tooltip is not None and tooltip is get_hover_filter(row)
        assert slot is type(panel)._open_history_search
        assert chat.input_area.toPlainText() == "drifox-zero 草稿。"
        assert tm.grab().save(str(root / f"stage-sidebar-{name}.png"))
        states.append(
            dict(
                name=name,
                text=title._full_text,
                tip=row.toolTip(),
                height=row.minimumHeight(),
                spacing=row.layout().spacing(),
                styled="#6a45de" in title.styleSheet(),
                clicks=panel.property("zeroSidebarClicks") or 0,
            )
        )

    def wait(fn):
        for _ in range(120):
            if fn():
                yield 90
                return
            yield 50
        raise AssertionError((row.toolTip(), title._full_text, row.minimumHeight(), directory in _retry))

    capture("original")
    assert title._full_text == row.toolTip() == "新建对话"
    signature = "    def _open_history_search(self):\n"
    updated = (
        source.replace('_ElidedLabel("新建对话", self._new_chat_row)', '_ElidedLabel("发起新聊天", self._new_chat_row)')
        .replace(
            'install_hover_tooltip(self._new_chat_row, "新建对话")',
            'install_hover_tooltip(self._new_chat_row, "打开新聊天")',
        )
        # 从窗口投递的点击还会触发悬停离开，离开时恢复的提示与初值一起改。
        .replace('self._new_chat_row.setToolTip("新建对话")', 'self._new_chat_row.setToolTip("打开新聊天")')
        .replace(
            "new_row_layout.addWidget(self._new_chat_label, 1)",
            "new_row_layout.addWidget(self._new_chat_label, 1)\n"
            '        live_title_style = "color: #6a45de; font-weight: 600;"\n'
            "        self._new_chat_label.setStyleSheet(live_title_style)",
        )
        .replace("self._new_chat_row.setMinimumHeight(38)", "self._new_chat_row.setMinimumHeight(46)")
        .replace("new_row_layout.setSpacing(10)", "new_row_layout.setSpacing(16)")
        .replace(
            signature,
            signature
            + '        self.setProperty("zeroSidebarClicks", (self.property("zeroSidebarClicks") or 0) + 1)\n        return\n',
        )
    )
    assert updated.count("zeroSidebarClicks") == 2
    # 模拟插件在重建时隐藏了仍持有鼠标的旧控件，直到下一轮事件循环仍未销毁。
    old = QWidget(tm)
    old.show()
    old.grabMouse()
    old.hide()
    write_text_keep_eol(target, updated)
    yield from wait(lambda: row.minimumHeight() == 46)
    assert slot.__code__ is not old_code and "zeroSidebarClicks" in slot.__code__.co_consts
    click_window()
    assert QWidget.mouseGrabber() is not old
    old.deleteLater()
    capture("live")
    assert states[-1]["text"] == "发起新聊天" and states[-1]["tip"] == "打开新聊天", states
    assert row.layout().spacing() == 16 and states[-1]["styled"] and states[-1]["clicks"] == 1
    # 后面的展示属性传入不兼容参数。在此之前应用的文字和样式、已经替换的槽都要恢复。
    broken = (
        updated.replace("发起新聊天", "应当撤销")
        .replace("#6a45de", "#ee0044")
        .replace("self._history_search_btn.setFixedSize(26, 26)", 'self._history_search_btn.setFixedSize("无效尺寸", 26)')
        .replace("or 0) + 1", "or 0) + 5")
    )
    assert broken.count("无效尺寸") == 1
    write_text_keep_eol(target, broken)
    yield from wait(lambda: directory in _retry)
    click_window()
    capture("error")
    assert states[-1] == dict(states[-2], name="error", clicks=2)
    write_text_keep_eol(target, source)
    yield from wait(lambda: directory not in _retry)
    capture("restored")
    assert states[-1] == dict(states[0], name="restored", clicks=2)
    assert title.styleSheet() == original_style and slot.__code__.co_code == old_code.co_code


def _drive_settings(root, chat, report):
    """设置页已打开时编辑导航构建与样式，保留页面、输入状态和消息草稿。"""
    from drifox_zero.loaders.live_source import _retry

    from tools.eol_guard import write_text_keep_eol

    directory = root / "plugins/qt_frontend"
    target = directory / "widgets/cards/settings/llm_settings_card.py"
    source = target.read_text(encoding="utf-8")
    chat._open_settings_popup()
    settings = chat._settings_popup
    settings._set_active_page("common")
    yield 1100
    assert settings.isVisible() and settings._current_tab == "common"
    page = settings._pages_stack.currentWidget()
    search = settings._nav_search
    title, back = settings._nav_title, settings._nav_back_btn
    original = search.styleSheet()
    search.insert("通用")
    search.setCursorPosition(1)
    calls = []
    search.textChanged.connect(calls.append)
    yield 150
    stages = report["settings"] = []

    def snapshot(tag):
        assert settings is chat._settings_popup and search is settings._nav_search
        assert settings._pages_stack.currentWidget() is page and settings._current_tab == "common"
        assert search.isVisible() and search.text() == "通用" and search.cursorPosition() == 1
        assert search.isUndoAvailable() and not calls
        assert title is settings._nav_title and back is settings._nav_back_btn
        assert chat.input_area.toPlainText() == "drifox-zero 草稿。"
        assert settings.grab().save(str(root / f"stage-settings-{tag}.png"))
        stages.append(
            dict(
                name=tag,
                title=title.text(),
                placeholder=search.placeholderText(),
                button=back.text(),
                styled="#f1e7ff" in search.styleSheet(),
            )
        )

    def wait(fn):
        for _ in range(120):
            if fn():
                yield 90
                return
            yield 50
        raise AssertionError(
            (title.text(), search.placeholderText(), back.text(), search.styleSheet(), directory in _retry)
        )

    snapshot("original")
    updated = (
        source.replace('QLabel("系统设置", nav)', 'QLabel("我的偏好", nav)')
        .replace('self._nav_search.setPlaceholderText("搜索设置")', 'self._nav_search.setPlaceholderText("查找偏好")')
        .replace('self._nav_back_btn.setText("返回对话")', 'self._nav_back_btn.setText("继续聊天")')
        .replace(
            "background: {Colors.HOVER_BG};\n                border: 1px solid {Colors.BORDER};\n                border-radius: 9px;\n                padding: 4px 8px;",
            "background: #f1e7ff;\n                border: 2px solid #6a45de;\n                border-radius: 9px;\n                padding: 4px 8px;",
        )
    )
    assert updated.count("#f1e7ff") == 1
    write_text_keep_eol(target, updated)
    yield from wait(lambda: title.text() == "我的偏好" and "#f1e7ff" in search.styleSheet())
    snapshot("live")
    assert search.placeholderText() == "查找偏好" and back.text() == "继续聊天"
    changed = search.styleSheet()
    # 标题、样式已部分回放后，另一个声明过的样式回调出错。
    broken = (
        updated.replace("我的偏好", "不能显示")
        .replace("#f1e7ff", "#ff0000")
        .replace(
            "def _nav_frame_style(self) -> str:",
            'def _nav_frame_style(self) -> str:\n        raise ValueError("设置页样式错误")',
        )
    )
    write_text_keep_eol(target, broken)
    yield from wait(lambda: directory in _retry)
    snapshot("error")
    assert title.text() == "我的偏好" and search.styleSheet() == changed
    write_text_keep_eol(target, source)
    yield from wait(lambda: directory not in _retry and title.text() == "系统设置")
    snapshot("restored")
    assert search.styleSheet() == original and back.text() == "返回对话" and search.placeholderText() == "搜索设置"
    search.undo()
    assert search.text() == "" and calls == [""]
    assert back.isVisible()
    back.click()
    yield from wait(lambda: not settings.isVisible() and chat.isVisible())
    assert chat.input_area.toPlainText() == "drifox-zero 草稿。"


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--zero-desktop", action="store_true", help="通过 Zero 桌面入口验证同一场景")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stress", action="store_true", help="连续更新工具栏并检查旧控件回收和信号次数")
    mode.add_argument("--stream", action="store_true", help="发送消息，在收到回复期间修改输入区，同时验证本机 IM")
    mode.add_argument("--context", action="store_true", help="流式工具请求跨越压缩线后自动生成并使用摘要")
    mode.add_argument("--team", action="store_true", help="运行建团、收发信、看板、Leader 审批和解散流程")
    mode.add_argument("--team-mail", action="store_true", help="验证团队成员互发消息、会话跳转和重启恢复")
    mode.add_argument("--mailbox", action="store_true", help="验证 send_parent 汇报、提问、回答与最终通知")
    mode.add_argument("--subagent", action="store_true", help="实际派发 build 子代理并列出项目顶层目录")
    mode.add_argument("--history", action="store_true", help="实际点击桌面历史会话侧栏")
    mode.add_argument("--handoff", action="store_true", help="两次启动 Qt，中间用标准输入输出和 HTTP 客户端续聊")
    parser.add_argument("--backend-python", help="独立会话服务的 Python 解释器")
    args = parser.parse_args()
    print(json.dumps(verify(**vars(args)), ensure_ascii=False, indent=2))
