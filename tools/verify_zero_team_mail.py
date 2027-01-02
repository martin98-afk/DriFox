"""真实启动隔离的 Qt 客户端，驱动系统团队插件和本机流式模型，检查成员互信。"""

import json
from time import monotonic, sleep
from unittest.mock import patch

from tools.eol_guard import write_text_keep_eol as write

START = "请先检查会话切换"
PLAIN = "我检查了登录页，按钮间距已经统一。请再核对一下窄窗口里的换行。"
REPLIED = "已核对窄窗口，按钮和正文都可以正常换行。"
BUSY = "请顺便检查标题折叠后，右侧的会话按钮能否正常打开。"
ACK = "标题折叠和会话跳转可以独立使用。"
BG = "新版引用已经接入。请核对历史回放。"
BGA = "历史回放验证完成。"
HOLD = "先检查引用样式，完成前等我补充一条。"
FOLLOW = "补充核对图标尺寸。"
OTHER = "请同时核对另一位成员的草稿。"


class TeamMail:
    def __init__(self, root):
        self.root = root

    def tool_request(self, handler, messages):
        if any("_team_mail" in m or "_team_quote" in m for m in messages):
            write(self.root / "leaked", "1")
        body = json.dumps(messages, ensure_ascii=False)
        handler.chunks = 4
        if "对话标题助手" in body or "根据对话生成标题" in body:
            handler.reply = "检查成员会话切换"
        elif FOLLOW in body:
            handler.reply = "图标尺寸已核对。"
        elif HOLD in body:
            write(self.root / "holding", "1")
            start = monotonic()
            while not (self.root / "resume").exists() and monotonic() - start < 12:
                sleep(0.025)
            handler.reply = "已检查引用样式。"
        elif OTHER in body:
            handler.reply = "草稿已核对。"
        elif BG in body:
            handler.reply = BGA
        elif BUSY in body:
            handler.reply = ACK
        elif START in body:
            write(self.root / "incoming", "1")
            start = monotonic()
            while not (self.root / "proceed").exists() and monotonic() - start < 12:
                sleep(0.025)
            handler.reply = "已检查会话切换。"
        elif PLAIN in body:
            handler.reply = REPLIED
        else:
            handler.reply = "已收到。"


def drive_team_mail(root, chat, tm, wait):
    from plugins.qt_frontend.widgets.common_dialogs import ConfirmDialog
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    tm.resize(1220, 860)

    def cards():
        return [
            w
            for i in range(chat.chat_layout.count())
            if isinstance((w := chat.chat_layout.itemAt(i).widget()), MessageCard)
        ]

    def quotes():
        return [
            (card, b["data"])
            for card in cards()
            for b in (card._content_data if isinstance(card._content_data, list) else ())
            if b.get("custom_type") == "team_mail"
        ]

    def dump(stage):
        assert tm.grab().save(str(root / f"stage-{stage}.png"))

    def dom(card, expr):
        result = []
        card.viewer.page().runJavaScript(expr, result.append)
        yield from wait(lambda: bool(result), "chat DOM")
        return result[0]

    def ready(text):
        for c, meta in quotes():
            if meta["body"] == text and c.viewer and getattr(c.viewer, "_is_js_ready", False):
                return True
        return False

    def check(text, target, stage):
        try:
            yield from wait(lambda: ready(text), stage + " ready", 9)
        except TimeoutError as exc:
            saved = chat.backend.session_store.get_full_messages(chat._current_session_id) or []
            cards_seen = [(m.get("id"), m.get("body") == text, c.viewer._is_js_ready if c.viewer else None)
                          for c, m in quotes()]
            mails_saved = [(m.get("_team_mail") or {}).get("id") for m in saved if m.get("_hook_event") == "TeamMail"]
            raise AssertionError(f"{stage}: {cards_seen=}, {mails_saved=}") from exc
        yield 500
        dump(stage)
        card, meta = next((c, m) for c, m in quotes() if m["body"] == text)
        assert meta["from_window"] == target
        html = yield from dom(card, "document.getElementById('content-placeholder').innerText")
        assert text in html and "成员会话" in html and "任务邮件" not in html, html
        result = yield from dom(
            card, "document.querySelector('.smp-who').click();document.querySelector('.smp-quote').dataset.expanded"
        )
        assert result == "false", result
        yield 250
        if stage == "plain":
            dump(stage + "-fold")
        yield from dom(card, "document.querySelector('.smp-foot button').click();true")
        yield from wait(lambda: chat._current_session_id == target, stage + " clicked", 5)
        yield 500
        if stage == "plain":
            dump(stage + "-opened")
        assert box.toPlainText() == (draft if stage == "reverse" else ""), box.toPlainText()

    def repaint(card, label):
        for _ in range(90):
            value = yield from dom(card, "document.querySelector('.smp-verb')?.textContent || ''")
            if value == label:
                return
            yield 60
        raise AssertionError((label, value))

    def send(agent, target, text):
        event = manager.send_task(by[agent], agent, f"{target}@{by[target]}", text, from_run_id=rid, to_run_id=rid)
        assert event
        return event

    registry = UIPluginRegistry.get_instance()
    assert registry.get_content_renderer("team_mail")
    manager = chat._get_team_manager()
    box = chat.input_area
    draft = "核对完成后请整理检查记录。"
    previous = root / "mailbox-first.json"
    if previous.is_file():
        by = json.loads((root / "members").read_bytes())
        leader = by["leader"]
        record = chat.history_manager.get_session_by_session_id(leader, cache_messages=False)
        assert record, leader
        if chat.backend.selected_session_id != leader:
            chat._load_session_from_record(record)
        yield from wait(lambda: chat._current_session_id == leader and ready(BG), "restart")
        saved = chat.backend.session_store.get_full_messages(leader)
        routes = [m["_team_mail"] for m in saved if m.get("_hook_event") == "TeamMail"]
        assert [m["from_window"] for m in routes] == [by[k] for k in ("plan", "review", "build")], routes
        assert len({m["id"] for m in routes}) == 3
        yield from check(BG, by["build"], "restarted-build")
        assert not (root / "leaked").exists()
        reverse = chat.backend.session_store.get_full_messages(by["plan"])
        assert [m["_team_mail"]["from_window"] for m in reverse if m.get("_hook_event") == "TeamMail"] == [leader]
        expected = json.loads((root / "interleaved").read_text())
        for role, ids in expected.items():
            stored = chat.backend.session_store.get_full_messages(by[role])
            assert [m["_team_mail"]["id"] for m in stored if m.get("_hook_event") == "TeamMail"] == ids
        report = json.loads(previous.read_bytes())
        count = len(routes) + 1 + sum(map(len, expected.values()))
        write(root / "result.json", json.dumps(dict(report, restarted=True, deliveries=count)))
        return
    with patch.object(ConfirmDialog, "exec_", lambda obj: obj.confirmed.emit()):
        chat._handle_team_load("default-team")
    yield from wait(lambda: len(manager.get_members()) == 4, "four team members")
    by = {m["agent_name"]: m["window_id"] for m in manager.get_members()}
    assert len(by) == 4
    write(root / "members", json.dumps(by))
    rid = manager.get_member_run_id(by["leader"])
    assert chat._current_session_id == by["leader"] and rid
    leader = by["leader"]
    box.setPlainText(draft)
    assert chat._input_draft_key() == leader
    first_mail = send("plan", "leader", PLAIN)
    try:
        yield from wait(
            lambda: any(REPLIED in c.get_plain_text() for c in cards()) and not chat._is_streaming, "team idle complete"
        )
    except TimeoutError as exc:
        mail = next((m for m in manager.get_mailbox_mails(leader) if m["id"] == first_mail), {})
        saved = chat.backend.session_store.get_full_messages(leader) or []
        raise AssertionError(f"team idle: {mail.get('status')=}, {chat._is_streaming=}, "
                             f"roles={[(m.get('role'), m.get('_hook_event')) for m in saved]}, "
                             f"cards={len(cards())}") from exc
    assert box.toPlainText() == draft
    path = root / "plugins/system-team/ui/mail_quote.py"
    source = path.read_text()
    first = quotes()[0][0]
    assert 'description = "成员来信"' in source
    try:
        write(path, source.replace('description = "成员来信"', 'description = "团队来信"'))
        yield from repaint(first, "团队来信")
        dump("reloaded")
    finally:
        write(path, source)
    yield from repaint(first, "成员来信")
    assert quotes()[0][0] is first
    yield from check(PLAIN, by["plan"], "plain")
    # 从成员会话接收反向来信，点击同款引用回到最初的会话。
    send("leader", "plan", REPLIED)
    yield from wait(lambda: ready(REPLIED) and not chat._is_streaming, "reverse complete")
    yield from check(REPLIED, leader, "reverse")
    yield from wait(lambda: chat._current_session_id == leader and ready(PLAIN), "return")
    assert len(quotes()) == 1
    assert box.toPlainText() == draft, chat._input_draft_texts
    box.setPlainText(START)
    chat._on_send_clicked()
    yield from wait(lambda: (root / "incoming").exists(), "confirm busy")
    busy_mail = send("review", "leader", BUSY)
    assert [m["id"] for m in manager.get_pending_tasks(leader)] == [busy_mail]
    write(root / "proceed", "1")
    try:
        yield from wait(
            lambda: any(ACK in c.get_plain_text() for c in cards()) and not chat._is_streaming, "team busy complete"
        )
    except TimeoutError as exc:
        mails = [(m["id"], m["status"]) for m in manager.get_mailbox_mails(leader)]
        raise AssertionError(f"team busy: {mails=}, {chat._is_streaming=}, {chat.backend.session_snapshot(leader)=}") from exc
    assert [m["body"] for _, m in quotes()].count(PLAIN) == 1
    yield from check(BUSY, by["review"], "busy")
    send("build", "leader", BG)
    yield from wait(
        lambda: any(
            BGA in str(m.get("content"))
            for m in chat.backend.session_store.get_full_messages(leader)
            if m["role"] == "assistant"
        ),
        "background response",
    )
    assert chat._current_session_id == by["review"]
    tm._select_team_member(leader)
    yield from wait(lambda: chat._current_session_id == leader and ready(BG), "return-background")
    yield 350
    if chat._has_more_history_batches():
        chat._load_more_history_batches()
        yield 500
    if not any(meta["body"] == PLAIN for _, meta in quotes()):
        chat._restore_batch_ui(0)
        yield 500
    dump("history")
    assert [m["body"] for c, m in quotes()] == [PLAIN, BUSY, BG], quotes()
    yield from check(BG, by["build"], "background")

    # 当前成员处理第一封信时切走，新会话仍可收信，旧会话也要按原顺序收到补充。
    first = send("plan", "build", HOLD)
    yield from wait(lambda: (root / "holding").exists() and bool(manager.get_running_tasks(by["build"])), "build handling")
    tm._select_team_member(by["review"])
    yield from wait(lambda: chat._current_session_id == by["review"], "switch during delivery")
    assert not chat._team_processing and chat._current_team_mail is None
    other = send("plan", "review", OTHER)
    second = send("leader", "build", FOLLOW)

    def done(role, ids):
        mails = manager.get_mailbox_mails(by[role])
        return all(any(m["id"] == token and m["status"] == "done" for m in mails) for token in ids)

    yield from wait(lambda: done("review", [other]) and ready(OTHER), "independent member")
    assert [m["id"] for m in manager.get_running_tasks(by["build"])] == [first]
    write(root / "resume", "1")
    yield from wait(lambda: done("build", [first, second]), "background turn finished")
    assert chat._current_session_id == by["review"] and not manager.get_running_tasks(by["build"])
    yield from check(OTHER, by["plan"], "switched")
    write(root / "interleaved", json.dumps({"build": [first, second], "review": [other]}))
    chat.history_manager.flush()
    write(
        root / "result.json",
        json.dumps(
            {
                "draft": True,
                "reloaded": True,
                "team": True,
                "idle": True,
                "busy": True,
                "background": True,
                "navigation": 5,
                "switch_during_delivery": True,
                "reverse": True,
            }
        ),
    )
