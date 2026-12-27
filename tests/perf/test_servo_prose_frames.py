"""逐帧记录真实 Servo 消息卡；设置 DRIFOX_PROSE_FRAMES 可保留完整 PNG 序列。"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import time

from PIL import Image, ImageChops
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget
import pytest

from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.modules.chat_area_module import install_chat_scrolling
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tools.eol_guard import write_text_keep_eol

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


@pytest.mark.parametrize("compact", [False, True], ids=["original", "compact"])
def test_prose_frames_during_tool_rounds_and_charts(qtbot, monkeypatch, tmp_path, request, compact):
    if compact:
        request.getfixturevalue("compact_output_plugin")
    directory = Path(os.environ.get("DRIFOX_PROSE_FRAMES", tmp_path)) / ("compact" if compact else "original")
    directory.mkdir(parents=True, exist_ok=True)
    card = MessageCard("assistant", animate_entry=False)
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(880, 1000)
    area.setWidgetResizable(True)
    body = QWidget()
    layout = QVBoxLayout(body)
    layout.addWidget(card)
    layout.addStretch()
    area.setWidget(body)
    install_chat_scrolling(area)
    area.show()
    card.ensure_rendered()
    view = card.viewer
    js = view._run_js_sync
    frames = []
    checks = []
    arrivals = []
    saves = []
    stage = "开始"
    started = time.perf_counter()
    present = view._present_frame

    def record(*args, **kwargs):
        present(*args, **kwargs)
        if view._image.isNull():
            return
        name = f"{len(frames):04}.png"
        frames.append((name, round((time.perf_counter() - started) * 1000, 2), stage, view._image_y))
        # QImage 隐式共享快照；压缩与写盘在后台执行。
        saves.append(writer.submit(QImage(view._image).save, str(directory / name), "PNG"))

    def prose(anchor, chunks):
        nonlocal stage
        stage = anchor
        phase = "final" if anchor == "最终结论" else "process"
        card.append_text("**" + anchor + "**", output_phase=phase)
        paragraph = "Array.from(document.querySelectorAll('.v2-live-text p')).at(-1)"
        qtbot.waitUntil(lambda: js(f"{paragraph}?.textContent") == anchor, timeout=10000)
        qtbot.wait(100)
        rect = js(f"""(() => {{
            const p = {paragraph}, r = p.getBoundingClientRect();
            return [r.x, r.y - document.body.getBoundingClientRect().y, r.width, parseFloat(getComputedStyle(p).lineHeight), devicePixelRatio];
        }})()""")
        first = len(frames) - 1
        if compact and anchor == "第二轮结果":
            # 取工具组与前一段的真实间距，覆盖前一段仍保留流式包装时的首帧。
            gap = js("""(() => {
                const b = document.querySelectorAll('.dfx-group-button')[1];
                const p = Array.from(b.previousElementSibling.querySelectorAll('p')).at(-1);
                return b.getBoundingClientRect().top - p.getBoundingClientRect().bottom;
            })()""")
            assert gap == pytest.approx(8, abs=0.1)
        initial_width = area.viewport().width()
        arrivals.append(round((time.perf_counter() - started) * 1000, 2))
        for chunk in chunks:
            card.append_text(chunk, output_phase=phase)
            qtbot.wait(38)
        expected = anchor + "".join(chunks)
        qtbot.waitUntil(lambda: js(f"{paragraph}?.textContent") == expected, timeout=10000)
        qtbot.wait(100)
        assert area.viewport().width() == initial_width
        checks.append((first, len(frames) - 1, rect))

    def tool(action, key, path):
        nonlocal stage
        stage = action + " " + path
        args = {"path": path}
        if action == "调用":
            card.update_tool_streaming(key, "read", args)
            qtbot.wait(65)
        else:
            card.finish_tool_streaming(key, "read", args)
            card.append_tool_result("read", args, result="已核对，共 24 条记录。", tool_call_id=key)
            qtbot.wait(80)

    try:
        with ThreadPoolExecutor(max_workers=1) as writer:
            qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
            assert bool(view._tool_compact_mode) == compact
            monkeypatch.setattr(view, "_present_frame", record)
            card.start_streaming_anim()
            prose("核对范围", ["，先读取两份记录，再比较各组的", "处理时间。"])
            tool("调用", "source", "source.csv")
            tool("调用", "timing", "timing.csv")
            tool("返回", "timing", "timing.csv")
            tool("返回", "source", "source.csv")
            prose("第一轮结果", ["，两份记录的笔数一致。", "合并相同日期后，可以绘制每日完成量。"])
            stage = "绘制柱形图"
            card.append_text(
                '\n\n```echarts\n{"xAxis":{"type":"category","data":["甲","乙","丙"]},', output_phase="process"
            )
            qtbot.wait(90)
            card.append_text('"yAxis":{},"series":[{"type":"bar","data":[8,11,5]}]}\n```\n\n', output_phase="process")
            qtbot.waitUntil(lambda: bool(js("!!document.querySelector('.echarts-container canvas')")), timeout=15000)
            js("window.firstChart = document.querySelector('.echarts-container canvas')")
            prose("图中读数", ["，第二组最高，", "与原始记录一致。"])
            tool("调用", "detail", "exceptions.csv")
            tool("返回", "detail", "exceptions.csv")
            prose("第二轮结果", ["，复核异常记录以后，", "三组样本仍然可以直接比较。"])
            stage = "绘制关系图"
            card.append_text("\n\n```mermaid\ngraph LR\n A[读取] --> B[统计]\n", output_phase="process")
            qtbot.wait(80)
            card.append_text(" B --> C[复核]\n```\n\n", output_phase="process")
            qtbot.waitUntil(lambda: bool(js("!!document.querySelector('.mermaid-block svg')")), timeout=15000)
            prose("图中顺序", ["，统计位于读取和复核之间。"])
            tool("调用", "total", "totals.csv")
            tool("返回", "total", "totals.csv")
            prose(
                "最终结论",
                [
                    "，柱形图给出分组数量，关系图说明复核顺序。",
                    "将原始数据按日期排序，再逐日检查，所有记录都能与原表逐项对应。",
                    "误差主要来自重复登记，合并后仍然可以看到第二组的处理量最高。",
                    "两种方法得到一致结果。",
                ],
            )
            stage = "结束"
            card.finish_streaming()
            qtbot.wait(350)
            assert js("document.querySelector('#content-placeholder').textContent.includes('两种方法得到一致结果。')")
            assert js("firstChart === document.querySelector('.echarts-container canvas')")
            monkeypatch.setattr(view, "_present_frame", present)
            assert all(save.result() for save in saves)
    finally:
        monkeypatch.setattr(view, "_present_frame", present)
        card.cleanup()
        write_text_keep_eol(
            directory / "frames.json",
            json.dumps({"frames": frames, "checks": checks, "arrivals": arrivals}, ensure_ascii=False),
        )

    # 同一段的每帧都与完成图比较。行末多检查一行，捕获短暂另起一行的墨迹。
    progress = []
    for first, last, (x, y, width, line, ratio) in checks:
        assert last > first

        def crop(index):
            name, _, _, offset = frames[index]
            top = round((y - offset) * ratio)
            with Image.open(directory / name) as image:
                # Servo 提交透明画布，按卡片的浅色底合成后再检查墨迹。
                canvas = Image.new("RGB", image.size, "white")
                canvas.paste(image, mask=image.getchannel("A"))
                box = (round(x * ratio), top, round((x + width) * ratio), top + round(3 * line * ratio))
                # 卡片增高前，视口之外仍是空白。
                region = Image.new("RGB", (box[2] - box[0], box[3] - box[1]), "white")
                region.paste(canvas, (-box[0], -box[1]))
                return region

        initial = crop(first)
        final = crop(last)
        steps = []
        previous = None
        previous_mask = None
        for i in range(first, last + 1):
            visible = crop(i)
            changed = ImageChops.difference(initial, visible).convert("L").point(lambda v: 255 if v > 32 else 0)
            wrong = ImageChops.difference(final, visible).convert("L").point(lambda v: 255 if v > 32 else 0)
            changed = changed.convert("1")
            if previous_mask is not None:
                assert not ImageChops.subtract(previous_mask.convert("L"), changed.convert("L")).getbbox(), frames[i]
            previous_mask = changed
            if previous is None or ImageChops.difference(previous, visible).getbbox():
                steps.append(frames[i][1])
                previous = visible
            mismatch = ImageChops.logical_and(changed, wrong.convert("1"))
            assert mismatch.getbbox() is None, (frames[i], mismatch.getbbox())
        assert len(steps) >= 4
        progress.append(steps)
    # 每段完成后，下一次工具调用、图表接管和最终定稿也不能移动已显示的首行。
    # 用原图中标题的实际像素校验，不依赖段落节点在替换前后保持相同身份。
    stable = {}
    for i, (name, _, _, offset) in enumerate(frames):
        with Image.open(directory / name) as image:
            for _, last, (x, y, width, line, ratio) in checks:
                if i < last:
                    continue
                left, top = round(x * ratio), round((y - offset) * ratio)
                right, bottom = left + round(min(64, width) * ratio), top + round(line * ratio)
                if top < 0 or bottom > image.height:
                    continue
                pixels = image.crop((left, top, right, bottom)).tobytes()
                assert pixels == stable.setdefault(last, pixels), (frames[last], frames[i])
    assert len(stable) == len(checks)
    write_text_keep_eol(directory / "progress.json", json.dumps(progress))
