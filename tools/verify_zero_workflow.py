"""离屏开发回归。运行 python -m tools.verify_zero_workflow [--artifacts 输出目录]。"""

import argparse
import asyncio
import json
import os
import shutil
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import cast

from tools.eol_guard import write_text_keep_eol as write
from tools.fake_llm import _Handler, _split_chunks

_PROMPTS = ("桌面开发验收", "测试后台独立会话", "后台开发验收")
_HEALTH = "\n\ndef __drifox_health__():\n    return True\n"


def _answer(prompt):
    return "".join(f"{prompt}第{i}段，校验中文和标点。\n" for i in range(1, 41)).strip()


@contextmanager
def prepare(project, root, *, showcase=None):
    from tools.verify_zero_stream import loopback

    # 由模型端设置两道屏障，慢机器也能在各自回合中途编辑。放行后仍经 HTTP 逐帧传输。
    class Model(_Handler):
        def tool_request(self, request):
            body = json.dumps(request["messages"][-1], ensure_ascii=False)
            (self.index,) = (i for i, prompt in enumerate(_PROMPTS) if prompt in body)
            self.reply = _answer(_PROMPTS[self.index])
            self.sent = 0

        def send_delta(self, delta, finish=None):
            super().send_delta(delta, finish)
            if "content" not in delta or not hasattr(self, "index"):
                return
            self.sent += 1
            if self.sent in (8, 24):
                write(root / f"ready-{self.sent}-{self.index}", "yes")
                deadline = time.monotonic() + 50
                while not (root / f"release-{self.sent}").exists():
                    if not root.exists() or time.monotonic() > deadline:
                        raise TimeoutError("开发回归没有放行流式响应")
                    time.sleep(0.02)

    target = root / "plugins/qt_frontend/widgets/bottom_input_area.py"
    write(target, target.read_text("utf-8") + _HEALTH)
    shutil.copy2(Path(__file__), root / "tools/verify_zero_scenario.py")
    if showcase is not None:
        for relative in (".drifox-plugin/plugin.json", "tools/showcase.py"):
            target = root / "data/plugins/showcase" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(showcase / relative, target)
    with loopback(project, root, handler_class=Model):
        yield


def _save(*edits):
    # 文件写入放在 Qt 线程之外，让监听器和主线程能在保存过程中正常调度。
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_save_files, edits)
        while not future.done():
            yield 5
        future.result()


def _save_files(edits):
    # 模拟 IDE 先写临时文件再原子替换。先准备整组字节，避免写大文件的间隔将同一次保存拆开。
    pending = []
    for i, (path, source) in enumerate(edits):
        temp = path.with_suffix(f".py.{i}.tmp")
        write(temp, source, reference=path.read_bytes())
        pending.append((temp, path))
    for temp, path in pending:
        temp.replace(path)


def _replace(source, marker, replacement):
    assert source.count(marker) == 1, marker
    return source.replace(marker, replacement)


def _add_search(source, caption, width):
    source = _replace(
        source,
        "class BottomToolbarModule(",
        """from PyQt5.QtWidgets import QLineEdit, QPushButton


class BottomToolbarModule(""",
    )
    anchor = "        capsule_layout.addWidget(host.attachment_btn)"
    return _replace(
        source,
        anchor,
        f"""        host.live_query = QLineEdit(host._toolbar_capsule)
        host.live_query.setPlaceholderText("{caption}")
        host.live_query.setFixedWidth({width})
        host.live_query.returnPressed.connect(host._submit_query)
        capsule_layout.addWidget(host.live_query)
        host.live_find = QPushButton("查找", host._toolbar_capsule)
        host.live_find.clicked.connect(host._submit_query)
        capsule_layout.addWidget(host.live_find)
{anchor}""",
    )


def _exercise_showcase(root, chat, host, wait):
    """社区工具的旧调用仍在执行时换代，核对注册信息、执行输出和失败恢复。"""
    from plugins.tool_runtime.execution.workspace import executor_for
    from plugins.tool_runtime.toolkit.registry import ToolRegistry

    path = root / "data/plugins/showcase/tools/showcase.py"
    source = path.read_text("utf-8")
    registry = ToolRegistry.get_instance()
    executor = executor_for(chat.backend.tool_executor.scope_id)
    entry = registry.get("showcase")
    assert executor and entry and entry.source == "plugin:showcase", entry
    fixture = root / "开发报告.md"
    write(fixture, "内容检查")
    started, release = root / "tool-started", root / "tool-release"
    notices = []

    def tool_label():
        active = registry.get("showcase")
        return active.cn_name if active else None

    def observe(result):
        if result.get("_plugin_name") == "showcase" and "tools" in result:
            notices.append(result["tools"])

    def submit(pool, title):
        return pool.submit(
            executor.execute,
            "showcase",
            {"paths": [str(fixture)], "caption": title},
            hook_context={"session_id": chat.backend.selected_session_id},
            trigger_hooks=False,
        )

    def verify_call(task, label):
        yield from wait("检查工具返回 " + label, task.done)
        result = task.result()
        assert result.success and result.content.startswith(label), result
        assert len(result.artifacts) == 1 and Path(result.artifacts[0]["path"]) == fixture, result
        assert result.artifacts[0]["kind"] == "text"

    def version(tag):
        text = _replace(source, 'cn_name="展示成果"', f'cn_name="展示成果{tag}"')
        return _replace(text, "已展示 {len(items)}", tag + "已展示 {len(items)}")

    marker = "    raws = _as_list(paths)"
    first = _replace(
        version("A"),
        marker,
        f"""    if caption == "长任务":
        import time

        Path({str(started)!r}).touch()
        until = time.monotonic() + 20
        while not Path({str(release)!r}).exists():
            if time.monotonic() > until:
                raise TimeoutError("等待重载超时")
            time.sleep(0.02)
{marker}""",
    )
    host.plugin_changed.connect(observe)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            yield from verify_call(submit(pool, "初始"), "已展示")
            yield from _save((path, first))
            yield from wait("工具 A 已发布", lambda: tool_label() == "展示成果A")
            running = submit(pool, "长任务")
            try:
                yield from wait("工具 A 正在执行", started.exists)
                yield from _save((path, version("B")))
                yield from wait("旧调用完成前发布 B", lambda: tool_label() == "展示成果B")
                assert not running.done()
                yield from verify_call(submit(pool, "并行新调用"), "B已展示")
            finally:
                write(release, "go")
            yield from verify_call(running, "A已展示")
            before = len(notices)
            yield from _save((path, version("C") + "\ndef unfinished(\n"))
            yield from wait("收到工具重载失败事件", lambda: False in notices[before:])
            assert tool_label() == "展示成果B"
            yield from verify_call(submit(pool, "旧版本保留"), "B已展示")
            yield from _save((path, version("C")))
            yield from wait("修复并发布 C", lambda: tool_label() == "展示成果C")
            yield from verify_call(submit(pool, "修复"), "C已展示")
            yield from _save((path, source))
            yield from wait("恢复社区插件源码", lambda: tool_label() == entry.cn_name)
            yield from verify_call(submit(pool, "恢复"), "已展示")
    finally:
        host.plugin_changed.disconnect(observe)
    return notices


def _verify_dom(card, wait):
    """核对渲染后的首尾文字，避免只检查后端快照而漏掉空白卡片。"""
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if not servo_host_path():
        return False
    card.ensure_rendered()
    yield from wait("正文视图就绪", lambda: hasattr(card.viewer, "page"))
    text = ""
    for _ in range(60):
        result = []
        card.viewer.page().runJavaScript("document.body.innerText", result.append)
        yield from wait("读取正文视图", lambda: bool(result))
        text = str(result[0])
        if "桌面开发验收第40段" in text:
            assert text.count("桌面开发验收第1段") == text.count("桌面开发验收第40段") == 1
            assert _PROMPTS[1] not in text and _PROMPTS[2] not in text
            return True
        yield 50
    raise AssertionError((type(card.viewer), text[:200]))


def drive(app, root):
    from PyQt5 import sip
    from PyQt5.QtCore import Qt, QTimer
    from PyQt5.QtGui import QFontDatabase, QTextCursor
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QWidget

    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.loaders.live_source import _retry, _sources, reload_status, source_revision
    from plugins.extension_host.host import PluginHostService

    # Windows 的 offscreen 平台通常没有 Qt 自带字体。只在验收子进程中补充系统中文字体。
    if os.name == "nt" and not QFontDatabase().families():
        for name in ("msyh.ttc", "simhei.ttf", "simsun.ttc"):
            font = Path(os.environ["WINDIR"]) / "Fonts" / name
            if font.is_file() and QFontDatabase.addApplicationFont(str(font)) >= 0:
                break

    directory = root / "plugins/qt_frontend"
    toolbar = directory / "widgets/modules/bottom_toolbar_module.py"
    composer = directory / "widgets/bottom_input_area.py"
    helper = directory / "widgets/composer_buttons.py"
    main = directory / "main_widget.py"
    unrelated = directory / "loaders/isolated_ui.py"
    data = root / "data"
    service = data / "plugins/isolated-probe/services/__init__.py"
    original = {p: p.read_text("utf-8") for p in (toolbar, composer, helper, main, unrelated, service)}
    host = PluginHostService.get_instance()
    registry = CapabilityRegistry.get_instance()
    stages = []

    def receipt():
        return reload_status("qt_frontend")

    def wait(label, ready, timeout=14):
        start = time.monotonic()
        while not ready():
            if time.monotonic() - start > timeout:
                raise TimeoutError((label, receipt(), _retry.get(directory)))
            yield 20
        print("WORKFLOW", label, round(time.monotonic() - start, 2), flush=True)

    def active_chat():
        return next((w for w in app.allWidgets() if type(w).__name__ == "OpenAIChatToolWindow" and w.isVisible()), None)

    def ready():
        chat = active_chat()
        return (
            chat
            and getattr(chat, "_current_model_name", "") == "fake-llm"
            and host._plugin_watcher_started
            and not host._watcher_suppressed()
            and (data / "connected").exists()
            and all(p in _sources for p in original if p != service)
        )

    yield from wait("桌面与监听器就绪", ready, 35)
    chat = active_chat()
    assert chat is not None
    box, backend = chat.input_area, chat.backend
    mirror = type(box)()
    mirror.resize(500, 140)
    mirror.show()
    yield from wait("独立输入窗口就绪", lambda: mirror.isVisible() and not mirror._initializing)
    box.insertPlainText(_PROMPTS[0])
    assert box.send_btn.isEnabled()
    # PyQt5 的类型存根误把 QTest 命名空间声明成实例方法。
    click = cast(Callable[[QWidget, Qt.MouseButton], None], QTest.mouseClick)
    click(box.send_btn, Qt.MouseButton.LeftButton)
    yield from wait(
        "桌面首帧",
        lambda: (
            chat._is_streaming and chat._current_assistant_card and chat._current_assistant_card._stream_text_snapshot()
        ),
    )
    card, sid = chat._current_assistant_card, backend.selected_session_id
    write(data / "inbox", "yes")
    pool = registry.build_pool(host=chat, surface="ui", plugin="zero-loopback", declared={"session.background"})
    extra = pool["session.background"]("dev-workflow")
    extra_id = extra["info"]()["session_id"]
    updates = []
    disconnect = extra["send"](_PROMPTS[2], updates.append)
    worker = getattr(registry._service_scopes["isolated-probe"], "worker", None)
    assert worker is not None
    yield from wait("社区插件就绪", lambda: worker.snapshot()["ready"])
    pid = worker.action("service.isolated-probe:pid")

    def service_pid():
        with ThreadPoolExecutor(max_workers=1) as executor:
            task = executor.submit(asyncio.run, pid())
            yield from wait("调用隔离服务", task.done)
            return task.result()

    old_pid = yield from service_pid()
    assert old_pid == worker._current.process.pid
    drafts = ((box, "主窗口草稿：测试撤销"), (mirror, "浮窗草稿：不同内容"))
    for edit, text in drafts:
        assert not edit.toPlainText()
        edit.insertPlainText(text)
        cursor = edit.textCursor()
        cursor.setPosition(1)
        cursor.setPosition(4, QTextCursor.MoveMode.KeepAnchor)
        edit.setTextCursor(cursor)

    def check(label):
        assert chat.input_area is box and chat.backend is backend and backend.selected_session_id == sid
        assert chat._is_streaming and chat._current_assistant_card is card
        assert not (data / "delivered").exists()
        assert not any(e["type"] in ("run_finished", "run_stopped") for e in updates)
        for edit, text in drafts:
            assert edit.toPlainText() == text and edit.textCursor().selectedText() == text[1:4], label
            assert edit.document().isUndoAvailable()
        info = receipt()
        stages.append(
            dict(
                step=label,
                generation=info.get("generation", 0),
                state=info.get("state"),
                commit_ms={k: v for k, v in info.items() if k.endswith("_ms")},
                pending=sorted(p.name for p in _retry.get(directory, ())),
            )
        )
        print("STEP", stages[-1], flush=True)

    def gate(n):
        yield from wait(f"三路到达第{n}帧", lambda: all((root / f"ready-{n}-{i}").exists() for i in range(3)))
        prefix = "".join(_split_chunks(_answer(_PROMPTS[0]), 40)[:n])
        yield from wait("桌面已收到准确前缀", lambda: card._stream_text_snapshot() == prefix)

    yield from gate(8)
    check("streaming")
    beats = []

    def beat():
        beats.append((time.perf_counter(), stages[-1]["step"]))

    beat()
    timer = QTimer(mirror)
    timer.timeout.connect(beat)
    timer.start(10)
    method = "    def setup_ui(self):"
    callback = _replace(
        original[main],
        method,
        """    def _submit_query(self):
        self.live_query.setToolTip(self.input_area.query_title(self.live_query.text()))
        self.live_clicks = getattr(self, "live_clicks", 0) + 1

    def setup_ui(self):""",
    )
    yield from _save((main, callback))
    yield from wait("给旧窗口添加槽", lambda: hasattr(chat, "_submit_query"))
    # 不依赖文件名字典序。先保存引用方，再保存定义方，二者属于同一组。
    edit_marker = "    def _finish_initialization(self):"
    content = _replace(
        original[composer],
        edit_marker,
        """    def query_title(self, query):
        return format_query(query)

    def _finish_initialization(self):""",
    )
    content += "\nfrom .composer_buttons import format_query\n"
    provide = original[helper] + '\n\ndef format_query(text):\n    return "匹配：" + text.strip()\n'
    first = _add_search(original[toolbar], "查找", 86)
    yield from _save((composer, content), (helper, provide), (toolbar, first))
    yield from wait("跨文件挂载搜索栏", lambda: hasattr(chat, "live_find") and hasattr(box, "query_title"))
    query, button = chat.live_query, chat.live_find
    row = chat._toolbar_capsule.layout()
    index = row.indexOf(chat.attachment_btn)
    assert row.indexOf(query) == index - 2 and row.indexOf(button) == index - 1
    assert query.isVisible() and button.isVisible() and query.width() == 86
    query.insert("热更新")
    query.setSelection(1, 2)
    button.click()
    assert query.toolTip() == "匹配：热更新" and chat.live_clicks == 1
    assert mirror.query_title(" 浮窗 ") == "匹配：浮窗"
    check("mounted")
    assert chat._bottom_toolbar_strip.grab().save(str(root / "stage-workflow-mounted.png"))

    yield from _save(
        (unrelated, original[unrelated] + "\ndef unfinished(\n"), (service, 'raise RuntimeError("未完成的服务")\n')
    )
    yield from wait(
        "两个插件同时拒绝候选", lambda: unrelated in _retry.get(directory, ()) and worker.snapshot()["error"]
    )
    assert (yield from service_pid()) == old_pid
    check("rejected")
    write(root / "release-8", "go")
    revised = _add_search(original[toolbar], "本页搜索", 107)
    yield from _save((toolbar, revised), (helper, provide.replace("匹配：", "命中：")))
    yield from wait("故障期间继续开发", lambda: query.width() == 107 and box.query_title("新") == "命中：新")
    assert receipt()["state"] == "partial" and _retry[directory] == {unrelated}
    assert chat.live_query is query and query.selectedText() == "更新" and query.isUndoAvailable()
    query.returnPressed.emit()
    assert query.toolTip() == "命中：热更新" and chat.live_clicks == 2
    check("partial")
    yield from gate(24)
    yield from _save((unrelated, original[unrelated]), (service, original[service] + "\n# 修复后重新发布\n"))
    yield from wait("两个插件恢复", lambda: directory not in _retry and worker.snapshot()["generation"] > 1)
    new_pid = yield from service_pid()
    assert new_pid != old_pid and new_pid == worker._current.process.pid
    check("repaired")

    def resize(width):
        return _replace(
            content, "self._agent_combo.setFixedSize(75, 28)", f"self._agent_combo.setFixedSize({width}, 28)"
        )

    previous = receipt()["generation"]
    yield from _save((composer, resize(133).replace(_HEALTH, _HEALTH.replace("True", "False"))))
    yield from wait("刷新后健康检查拒绝", lambda: composer in _retry.get(directory, ()))
    assert receipt()["stage"] == "health" and receipt()["generation"] == previous
    assert all(edit._agent_combo.width() == 75 for edit, _ in drafts)
    check("rolled-back")
    # 覆盖一连串格式化、自动保存和最后一次手动保存，中间版本不要求全部可见。
    yield from _save(*((composer, resize(width)) for width in range(95, 107)))
    yield from wait("两扇窗口应用最后一次保存", lambda: all(edit._agent_combo.width() == 106 for edit, _ in drafts))
    assert directory not in _retry and receipt()["generation"] > previous
    check("last-save")
    yield from _save((toolbar, original[toolbar]))
    yield from wait("含草稿的输入框阻止卸载", lambda: toolbar in _retry.get(directory, ()))
    assert query.text() == "热更新" and chat.live_query is query and chat.live_find is button
    button.click()
    assert chat.live_clicks == 3 and query.toolTip() == "命中：热更新"
    check("draft-protected")
    query.undo()
    assert not query.text()
    yield from _save((toolbar, original[toolbar] + "\n# 确认撤回搜索栏\n"))
    yield from wait("撤回临时功能", lambda: sip.isdeleted(query) and sip.isdeleted(button))
    assert not hasattr(chat, "live_query") and not hasattr(chat, "live_find") and directory not in _retry
    check("removed")
    # 整个功能分支撤回，确认所有已安装的定义均可卸载，延迟的文件通知不能重新发布旧版本。
    yield from _save(*((p, original[p]) for p in (composer, helper, main, toolbar)))
    yield from wait(
        "撤回全部跨文件改动",
        lambda: (
            directory not in _retry
            and not hasattr(chat, "_submit_query")
            and not hasattr(box, "query_title")
            and all(edit._agent_combo.width() == 75 for edit, _ in drafts)
        ),
    )
    check("restored")
    community = None
    if (data / "plugins/showcase").is_dir():
        community = yield from _exercise_showcase(root, chat, host, wait)
        check("community")
    timer.stop()
    beat()
    gaps = sorted(((end - start) * 1000, stage) for (start, stage), (end, _) in zip(beats, beats[1:]))
    assert len(gaps) > 2
    for stage in stages:
        samples = [duration for duration, label in gaps if label == stage["step"]]
        if samples:
            stage["max_gap_after_ms"] = round(max(samples), 2)
    write(root / "release-24", "go")
    yield from wait(
        "三个回合完成",
        lambda: (
            not chat._is_streaming
            and (data / "delivered").exists()
            and any(e["type"] == "run_finished" for e in updates)
        ),
    )
    assert updates[-1]["type"] == "run_finished" and updates[-1]["ok"]
    disconnect()
    assert card.get_plain_text().strip() == _answer(_PROMPTS[0])
    assert (data / "outbox").read_text("utf-8").strip() == _answer(_PROMPTS[1])
    ids = (sid, (data / "delivered").read_text("utf-8"), extra_id)
    assert all(ids) and len(set(ids)) == 3

    def history(session):
        return [
            m
            for m in backend.session_store.get_full_messages(session)
            if m["role"] in ("user", "assistant") and not m.get("_hook_event")
        ]

    yield from wait("三个会话独立落盘", lambda: all(len(history(session)) >= 2 for session in ids))
    turns = set()
    for session, prompt in zip(ids, _PROMPTS):
        question, answer = history(session)
        assert question["role"] == "user" and question["content"] == prompt
        assert answer["role"] == "assistant" and answer["content"] == _answer(prompt)
        turns.add(question["_turn_id"])
    assert len(turns) == 3
    dom = yield from _verify_dom(card, wait)
    assert directory not in _retry and receipt()["state"] == "committed"
    for path in (main, composer, helper, toolbar, unrelated):
        revision = source_revision("qt_frontend", path.relative_to(directory).as_posix())
        assert revision["state"] == "current", revision
        assert path.read_text("utf-8") == original[path]
    assert chat.window().grab().save(str(root / "stage-workflow-final.png"))
    for edit, text in drafts:
        assert edit.toPlainText() == text
        edit.undo()
        assert not edit.toPlainText()
        edit.redo()
        assert edit.toPlainText() == text
    mirror.close()
    mirror.deleteLater()
    write(
        root / "result.json",
        json.dumps(
            dict(
                stages=stages,
                community=community,
                rendered=dom,
                heartbeat_ms=dict(
                    samples=len(gaps),
                    p95=round(gaps[int(0.95 * len(gaps))][0], 2),
                    maximum=round(gaps[-1][0], 2),
                    longest_after=gaps[-1][1],
                ),
                turns=len(turns),
                clicks=chat.live_clicks,
                drafts=len(drafts),
                burst=12,
                pid_changed=new_pid != old_pid,
            ),
            ensure_ascii=False,
            indent=2,
        ),
    )


def run(artifacts=None, *, showcase=None):
    from tools.verify_zero_reload import verify

    return verify(artifacts, scenario=partial(prepare, showcase=showcase), scenario_timeout=140, scenario_servo=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--showcase", type=Path, help="可选的本地 showcase 社区插件目录")
    args = parser.parse_args()
    print(
        json.dumps(
            run(args.artifacts, showcase=args.showcase),
            ensure_ascii=False,
            indent=2,
        )
    )
