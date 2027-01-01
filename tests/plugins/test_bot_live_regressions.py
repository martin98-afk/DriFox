"""Mac 实机试用中暴露的 Bot 交互边界。在隔离目录回放，无外网、真实麦克风和系统输入。"""

import json
import io
import subprocess
import wave
from importlib import import_module
from threading import Event
from types import SimpleNamespace
from typing import Any
from zipfile import ZipFile

import pytest

from plugins.model_backend.contracts.stream_sink import StreamEvent
from tests.plugins.test_bot_activity import send
from tests.plugins.test_system_bot import bot  # noqa: F401


def test_new_upload_isolated_and_short_followup_after_restart(bot, qtbot, tmp_path, monkeypatch):
    """相同的篇幅要求不能合并两项任务，换题并重启后还能点名表格里的品种。"""
    first = bot.controller()
    source = tmp_path / "库存.xlsx"
    with ZipFile(source, "w") as archive:
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            """<worksheet><sheetData>
            <row><c r="A1" t="inlineStr"><is><t>水杯</t></is></c><c r="B1"><v>541</v></c></row>
            </sheetData></worksheet>""",
        )
    received = []

    def stream(cfg, messages, tools, *args):
        received.append((json.dumps(messages[1:], ensure_ascii=False), tools))
        yield StreamEvent("content_delta", text="资料已核对。")

    monkeypatch.setattr(bot.model, "stream", stream)
    subject = send(first, "蓝桥读书会有 24 人。只用一句话告诉我需要几桌。")
    qtbot.waitUntil(lambda: not first.active)
    file = first.store.attach(source)
    details = send(first, "请给出表内库存。只用一句话回答。", attachments=[file])
    qtbot.waitUntil(lambda: not first.active)
    assert subject["activityId"] != details["activityId"]
    assert "蓝桥" not in received[-1][0] and "B1=541" in received[-1][0] and not received[-1][1]
    row = first.data["jobs"][-1]
    send(first, "新任务，请为星港咖啡店写两句开业邀请。")
    qtbot.waitUntil(lambda: not first.active)
    first.shutdown()
    second = bot.Controller(tmp_path / "plugin_data")
    try:
        qtbot.waitUntil(lambda: row["userId"] in second.materials)
        asked = send(second, "水杯多领走 11 个，还剩多少？")
        qtbot.waitUntil(lambda: not second.active)
        assert asked["activityId"] == details["activityId"]
        history, tools = received[-1]
        assert "B1=541" in history and "星港" not in history and "蓝桥" not in history and not tools
        assert "materials" not in second.data
        assert "B1=541" not in second.store.path.read_text(encoding="utf-8")
    finally:
        second.shutdown()
        second.deleteLater()


def test_attachment_context_selection_and_edited_excerpt(bot):
    c = bot.controller()
    act = bot.api.activity
    target = c.primary
    jobs = c.data["jobs"]

    def submit(text, *, files=None, refs=None, requested=""):
        job, user = act.submission(target, jobs, text, files, refs, "", False, requested)
        target["chat"].append(user)
        jobs.append(job)
        return job, user

    j, row = submit("把礼品清单列成表格。")
    files = [dict(name="修改后.txt")]
    assert submit("用这份替换旧表", files=files)[0]["activityId"] == j["id"]
    excerpt = dict(id=target["id"], text="仅选中摘要", lineId=row["id"], excerptOnly=True)
    next_job, _ = submit("把礼品清单列成表格。", refs=[excerpt])
    assert next_job["activityId"] != j["id"]
    assert submit("用新版", files=files, requested=j["id"])[0]["activityId"] == j["id"]
    assert submit("另一个项目", files=files)[0]["activityId"] != j["id"]
    assert act.material_question("按各仓库列出余量。")
    assert not act.material_question("请把余量列成表格，另存到工作目录。")
    assert not act.material_question("需要联网查证的最新价格是多少？")
    assert submit("只需口头回答，不要使用工具。")[0]["noTools"]


def test_pending_upload_is_delivered_to_the_waiting_topic(bot):
    c = bot.controller()
    submit = bot.api.activity.submission
    job, user = submit(c.primary, [], "请整理客户名单", None, None, "", False, "")
    job.update(needsInput=True, status="completed")
    answer = bot.store.line(c.primary["name"], "请上传名单附件。", runId=job["id"], activityId=job["id"])
    c.primary["chat"].extend([user, answer])
    follow, _ = submit(c.primary, [job], "请查看附件。", [dict(name="客户名单.csv")], [], "", False, "")
    assert follow["activityId"] == job["id"]


def test_outcome_tracks_failed_write_by_destination_and_retry(bot):
    bot.controller()
    outcome = bot.api.activity.note_outcome
    calls = [
        dict(writeTarget="report.md", writeId="a", status="failed"),
        dict(writeTarget="report.md", writeId="b", status="completed"),
    ]
    failed = {}
    outcome(failed, [dict(toolEvents=calls)])
    assert failed == dict(needsInput=True, attention="未写入 report.md")
    calls.append(dict(writeTarget="report.md", writeId="a", status="completed"))
    success = {}
    outcome(success, [dict(toolEvents=calls)])
    assert not success.get("needsInput")
    denied = {}
    outcome(denied, [dict(toolEvents=[dict(name="read", target="memo.txt", status="failed")])])
    assert denied == dict(needsInput=True, attention="未能读取 memo.txt")
    outcome(wait := dict(botId="b"), [dict(botId="b", text="请补充具体的会议时间。")])
    assert wait["needsInput"]
    outcome(done := dict(botId="b"), [dict(botId="b", text="全文已交付。要我再调整语气吗？")])
    assert not done.get("needsInput")


def test_failed_delivery_can_be_reviewed_or_closed_without_resubmitting(bot, qtbot, monkeypatch):
    c = bot.controller()
    responses = []

    def stream(*args):
        responses.append(True)
        yield StreamEvent("content_delta", text="结果")

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "输出简报")
    qtbot.waitUntil(lambda: not c.active)
    job = c.data["jobs"][-1]
    job.update(needsInput=True, attention="未写入 简报.md")
    payload = {"jobId": job["id"]}
    info = c.api.invoke("team.recovery", dict(action="inspect", **payload))
    assert info["canRetry"] and "未写入 简报.md" in info["note"]
    assert c.api.invoke("team.recovery", dict(action="list", **payload))["jobs"]
    with pytest.raises(ValueError):
        c.api.invoke("team.recovery", dict(action="retry", **payload))
    c.api.invoke("team.activity.resolve", payload)
    assert not job["needsInput"] and job["resolved"] and len(responses) == 1
    assert not c.api.invoke("team.recovery", dict(action="inspect", **payload))["canRetry"]
    with pytest.raises(ValueError):
        c.api.invoke("team.activity.resolve", payload)


def test_approval_scope_key_preserves_action_and_displays_body(tmp_path):
    from plugins.tool_backend.execution.scoped import _file_detail, _request_identity

    host = {"read", "write"}
    first = dict(path="./memo.txt", description="检查")
    second = dict(path=str(tmp_path / "memo.txt"), description="再试一次")
    assert _request_identity("read", first, tmp_path, host) == _request_identity("read", second, tmp_path, host)
    assert first["path"] == "./memo.txt" and second["description"] == "再试一次"
    assert _request_identity("write", dict(first, content="A"), tmp_path, host) != _request_identity(
        "write", dict(second, content="B"), tmp_path, host
    )
    detail = _file_detail("write", dict(path="memo\n.txt", content="one\ntwo", mode="text"), tmp_path)
    assert detail.splitlines()[1] == "目标路径  memo\\n.txt"
    assert "mode" in detail and detail.endswith("one\ntwo")


def _recording(rate=16000, channels=1, seconds=1):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((channels, 2, rate, 0, "NONE", ""))
        wav.writeframes(b"\x10\x00" * rate * channels * seconds)
    return stream.getvalue()


@pytest.mark.parametrize("rate,channels", [(16000, 1), (44100, 1), (44100, 2), (48000, 1), (48000, 2)])
def test_shared_dictation_sends_pcm_not_paths_and_can_cancel(monkeypatch, rate, channels):
    from plugins.foundation.capabilities import local_speech as local

    monkeypatch.setattr(local, "_command", lambda: ("helper",))
    events = []
    cancelled = Event()

    class Worker:
        returncode = 0

        def __init__(self, command, **kwargs):
            assert kwargs["stdin"] == subprocess.PIPE
            events.append(command)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def poll(self):
            return self.returncode

        def kill(self):
            events.append("kill")

        def wait(self):
            events.append("wait")

        def communicate(self, payload, timeout):
            if events[-1][1] == "--check":
                assert payload is None
                return b"zh_CN\n", None
            if payload is not None:
                assert payload == b"\x10\x00" * rate * channels
                if events[-1][2] == "zh_CN":
                    self.returncode = None
                    cancelled.set()
                raise subprocess.TimeoutExpired(events[-1], timeout)
            return "下午三点 ，去开会。\n".encode(), None

    monkeypatch.setattr(local.subprocess, "Popen", Worker)
    fn = local.local_speech
    assert fn("available") and not events
    assert fn("check", locale="zh_CN") == "zh_CN"
    audio = _recording(rate, channels)
    assert fn("transcribe", audio) == "下午三点，去开会。"
    assert events[-1] == ["helper", "--pcm", "system", str(rate), str(channels)]
    assert fn("transcribe", audio, locale="zh_CN", cancelled=cancelled) == ""
    assert events[-2:] == ["kill", "wait"]
    assert fn("transcribe", audio, cancelled=cancelled) == ""
    assert events[-1] == "wait"


def test_invalid_audio_and_foreign_paths_never_start_helper(monkeypatch):
    from plugins.foundation.capabilities import local_speech as local

    monkeypatch.setattr(local, "_command", lambda: ("helper",))
    monkeypatch.setattr(local.subprocess, "Popen", lambda *a, **k: pytest.fail("不应启动"))
    invalid: list[Any] = [b"abc", _recording()[:-3], _recording(12000), _recording(seconds=66), "/not/an/audio/path"]
    for data in invalid:
        with pytest.raises(ValueError):
            local.local_speech("transcribe", data)
    with pytest.raises(ValueError):
        local.local_speech("check", locale="../../file")


def test_local_dictation_keeps_recording_private_and_cleans_up(bot, monkeypatch):
    speech = import_module(bot.__name__ + ".speech")
    parent = SimpleNamespace(c=bot.controller())
    calls = []

    def offline(action, audio=None, **options):
        calls.append((action, audio))
        if action == "available":
            return True
        if audio == b"timeout":
            raise RuntimeError("本机听写超时")
        return "下午三点"

    def resolve(name):
        assert name == "speech.local"
        return offline

    monkeypatch.setattr(speech.model, "capability", resolve)
    name, transcribe = speech.recognizer(parent)
    assert "本机" in name and transcribe(b"wav") == {"text": "下午三点"}
    with pytest.raises(speech.SpeechError, match="本机听写"):
        transcribe(b"timeout")
    assert calls == [("available", None), ("transcribe", b"wav"), ("transcribe", b"timeout")]
    with pytest.raises(speech.SpeechError, match="402") as caught:
        speech.transcribe_http(
            lambda *a, **k: dict(status=402, text="private details"), {"模型名称": "asr", "API_URL": "local"}, b"wav"
        )
    assert "private" not in str(caught.value)


def test_first_run_avatar_and_head_count_followup(bot, monkeypatch, qtbot):
    c = bot.controller()
    assert c.primary["avatar"]["shape"] == "pi-teacup"
    custom = dict(id="old", name="custom", role="Administrator", avatar=dict(shape="pi-custom-079"))
    assert bot.store.normalize(dict(bots=[custom], rooms=[]))["bots"][0]["avatar"] == custom["avatar"]
    calls = []

    def stream(cfg, messages, tools, *args):
        calls.append((messages[1:], tools))
        yield StreamEvent("content_delta", text="7 排，剩余 2 个空位。")

    monkeypatch.setattr(bot.model, "stream", stream)
    original = send(c, "一间教室每排可坐 13 人，89 人至少需要几排，剩几个空位？用一句话回答。")
    qtbot.waitUntil(lambda: not c.active)
    amended = send(c, "又来了 7 人呢？")
    qtbot.waitUntil(lambda: not c.active)
    assert amended["activityId"] == original["activityId"]
    assert len(calls) == 2 and all(not tools for _, tools in calls)
    assert "89 人" in calls[1][0][0]["content"] and "又来了" in calls[1][0][-1]["content"]


def test_model_credentials_rejected_then_user_picks_model(bot, qtbot, monkeypatch):
    c = bot.controller()
    calls = []

    class AuthError(Exception):
        status_code = 401

    def stream(config, messages, *args):
        calls.append(config["模型名称"])
        if len(calls) == 1:
            raise AuthError("do not display provider internals")
        yield StreamEvent("content_delta", text="已收到。")

    monkeypatch.setattr(bot.model, "resolve", lambda member: {"模型名称": member.get("modelKey") or "default"})
    monkeypatch.setattr(bot.model, "stream", stream)
    monkeypatch.setattr(c.api, "models", lambda: [{"key": "other:beta", "thinkingLevels": []}])
    original = send(c, "1+2 等于多少？")
    qtbot.waitUntil(lambda: not c.active)
    job = c.data["jobs"][-1]
    assert job["status"] == "error" and job["modelIssue"] == 401
    error_row = c.primary["chat"][-1]
    assert error_row["modelIssue"] == 401
    assert "401" in error_row["text"] and "登录" in error_row["text"] and "internals" not in error_row["text"]
    retry = dict(action="retry", confirm=True, jobId=job["id"])
    with pytest.raises(ValueError, match="不可用"):
        c.api.invoke("team.recovery", dict(retry, modelKey="unknown"))
    assert c.primary["modelKey"] == "" and calls == ["default"]
    job["toolCalls"] = 1
    with pytest.raises(ValueError, match="活动已更新"):
        c.api.invoke("team.recovery", dict(retry, modelKey="other:beta"))
    job["toolCalls"] = 0
    c.api.invoke("team.recovery", dict(retry, modelKey="other:beta"))
    qtbot.waitUntil(lambda: not c.active)
    assert calls == ["default", "other:beta"]
    assert c.primary["modelKey"] == "other:beta"
    assert c.data["jobs"][-1]["status"] == "completed" and job["dismissed"]
    assert c.data["jobs"][-1]["activityId"] == original["activityId"]


def test_no_fast_model_retry_after_output(bot, qtbot, monkeypatch):
    c = bot.controller()

    class TooManyRequests(Exception):
        status_code = 429

    def stream(*args):
        yield StreamEvent("content_delta", text="部分答复")
        raise TooManyRequests()

    monkeypatch.setattr(bot.model, "stream", stream)
    send(c, "解释微积分")
    qtbot.waitUntil(lambda: not c.active)
    assert c.data["jobs"][-1]["status"] == "error" and not c.data["jobs"][-1].get("modelIssue")
    assert "429" in c.primary["chat"][-1]["text"] and "modelIssue" not in c.primary["chat"][-1]


def test_pdf_text_and_unreadable_pages(bot, tmp_path, monkeypatch):
    from PyQt5.QtGui import QPainter, QPdfWriter

    docs = import_module(bot.__name__ + ".documents")
    assert "⽩桦厅 ⻘篁茶会 ⼀共 ① 3² ㎏".translate(docs._PDF_RADICALS) == "白桦厅 青篁茶会 一共 ① 3² ㎏"
    source = tmp_path / "交接.pdf"

    def prepare(count, text=False):
        writer = QPdfWriter(str(source))
        painter = QPainter(writer)
        try:
            if text:
                painter.drawText(100, 400, "River Pier 57")
            for _ in range(count - 1):
                assert writer.newPage()
            if text:
                painter.drawText(100, 400, "Held 3")
        finally:
            painter.end()

    prepare(3, True)
    assert not docs.prefix(source)
    try:
        content = docs.text(source)
    except ValueError as exc:
        if docs.sys.platform == "darwin" or "pdftotext" not in str(exc):
            raise
        monkeypatch.setattr(docs, "_pdf_pages", lambda path: iter(["River Pier 57", "", "Held 3"]))
        content = docs.text(source)
        assert "第 2 页  （没有可提取的文字）" in content
        return
    compact = "".join(content.split())
    assert compact.index("第1页RiverPier57") < compact.index("第2页（没有可提取的文字）") < compact.index("第3页Held3")
    prepare(1)
    with pytest.raises(ValueError, match="没有可提取的文字"):
        docs.text(source)
    prepare(101)
    with pytest.raises(ValueError, match="超过 100 页"):
        docs.text(source)
    source.write_bytes(b"not a document")
    with pytest.raises(ValueError, match="无法打开 PDF"):
        docs.text(source)


def test_pdf_optional_reader_and_page_limit(bot, tmp_path, monkeypatch):
    docs = import_module(bot.__name__ + ".documents")
    source = tmp_path / "文件 1.pdf"
    source.write_bytes(b"sample")
    monkeypatch.setattr(docs.shutil, "which", lambda command: None)
    with pytest.raises(ValueError, match="pdftotext"):
        list(docs._pdf_command(source))
    monkeypatch.setattr(docs.shutil, "which", lambda command: "pdftotext")
    response = SimpleNamespace(stdout=b"One\f\fThree\f")

    def run(command, **options):
        assert command[-2:] == [str(source.resolve()), "-"]
        assert not options.get("shell") and options["timeout"] <= 15
        return response

    monkeypatch.setattr(docs.subprocess, "run", run)
    monkeypatch.setattr(docs, "_pdf_pages", docs._pdf_command)
    assert "第 2 页  （没有可提取的文字）" in docs.text(source)
    response.stdout = b"a\f" * 101
    with pytest.raises(ValueError, match="超过 100 页"):
        docs.text(source)


def test_document_parts_are_text_only_and_malformed_material_is_explicit(bot, tmp_path):
    docs = import_module(bot.__name__ + ".documents")
    word = tmp_path / "agenda.docx"
    with ZipFile(word, "w") as archive:
        archive.writestr(
            "word/document.xml",
            """<w:document xmlns:w="urn:word"><w:body>
            <w:p><w:r><w:t>到场</w:t><w:t>时间</w:t></w:r></w:p><w:p><w:r><w:t>16:25</w:t></w:r></w:p>
            </w:body></w:document>""",
        )
        archive.writestr("word/other.xml", "unreferenced data")
    assert docs.text(word).endswith("到场时间\n16:25")
    slides = tmp_path / "slides.pptx"
    with ZipFile(slides, "w") as archive:
        archive.writestr("ppt/slides/slide12.xml", "<s><p><t>浮光馆</t></p></s>")
        archive.writestr("ppt/slides/slide2.xml", "<s><p><t>月桂厅</t></p></s>")
    content = docs.text(slides)
    assert content.index("月桂厅") < content.index("浮光馆")
    assert "第 2 页，共 2 页" in content
    with ZipFile(slides, "a") as archive:
        archive.writestr(
            "ppt/presentation.xml",
            '<list xmlns:r="r"><sldId r:id="later"/><sldId r:id="external"/><sldId r:id="earlier"/></list>',
        )
        archive.writestr(
            "ppt/_rels/presentation.xml.rels",
            """<relationships>
             <rel Id="later" Target="slides/slide12.xml"/>
             <rel Id="earlier" Target="/ppt/slides/slide2.xml"/>
             <rel Id="external" TargetMode="External" Target="slides/slide7.xml"/>
             </relationships>""",
        )
        archive.writestr("ppt/slides/slide7.xml", "<s><p><t>未使用页面</t></p></s>")
    reordered = docs.text(slides)
    assert reordered.index("浮光馆") < reordered.index("月桂厅") and "未使用页面" not in reordered
    book = tmp_path / "warehouse.xlsx"
    with ZipFile(book, "w") as archive:
        archive.writestr("xl/_rels/workbook.xml.rels", '<r><x Id="e" Target="worksheets/sheet5.xml"/></r>')
        archive.writestr("xl/workbook.xml", '<w xmlns:r="r"><sheet r:id="e" name="南仓"/></w>')
        archive.writestr("xl/sharedStrings.xml", "<sst><si><r><t>礼</t></r><r><t>袋</t></r></si></sst>")
        archive.writestr(
            "xl/worksheets/sheet5.xml",
            """<worksheet><sheetData>
            <row><c r="A2" t="s"><v>0</v></c><c r="C2"><v>14</v></c><c r="D2"><f>10+14</f></c></row>
            </sheetData></worksheet>""",
        )
    text = docs.text(book)
    assert "工作表 南仓" in text and "A2=礼袋" in text and "C2=14" in text and "未计算公式 10+14" in text
    with ZipFile(word, "w") as archive:
        archive.writestr("word/document.xml", "<!DOCTYPE document><document><p><t>text</t></p></document>")
    with pytest.raises(ValueError, match="文档类型"):
        docs.text(word)
    word.write_bytes(b"not an office file")
    with pytest.raises(ValueError, match="文档无法读取"):
        docs.text(word)


def test_failed_attachment_never_sends_filename_as_input(bot, tmp_path, qtbot, monkeypatch):
    c = bot.controller()
    item = tmp_path / "broken.bin"
    item.write_bytes(b"\xff\0\7")
    monkeypatch.setattr(bot.model, "stream", lambda *args: pytest.fail("不完整材料不能被发送给模型"))
    send(c, "请查看附件。", attachments=[c.store.attach(item)])
    qtbot.waitUntil(lambda: not c.active)
    job = c.data["jobs"][-1]
    assert job["status"] == "error" and "broken.bin" in job["error"] and "正文" in job["error"]
    assert not bot.turn.recent_materials(c.store.home, [("x", [dict(path=str(item), name="outside")])])
