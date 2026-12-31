"""用真实离屏消息卡记录连续小包的可见文字更新间隔和最后一包的追赶耗时。"""

import hashlib
import json
import statistics

import pytest

from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


@pytest.fixture
def stream_card(qtbot):
    card = MessageCard("assistant", animate_entry=False)
    card.resize(660, 340)
    card.show()
    card.ensure_rendered()
    view = card.viewer
    js = view._run_js_sync
    try:
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
        card.start_streaming_anim()
        yield card, js
    finally:
        # 池化的页面可能被下一条消息复用，观察器不能跨用例采样。
        js(
            "window.cadenceObserver?.disconnect(); delete window.cadenceObserver;"
            "delete window.cadenceSamples; delete window.arrivals"
        )
        card.cleanup()
        card.close()
        card.deleteLater()


@pytest.mark.parametrize("size, interval, reasoning", [(4, 90, False), (14, 90, False), (1, 35, False), (4, 90, True)])
def test_stream_cadence(qtbot, stream_card, size, interval, reasoning):
    card, js = stream_card
    if js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
        pytest.skip("系统关闭动效")
    js("""window.cadenceSamples = [];
        window.arrivals = [];
        window.cadenceObserver = new MutationObserver(() => {
            const el = document.querySelector('.v2-live-text');
            if (el && el.textContent.length !== cadenceSamples.at(-1)?.[1])
                cadenceSamples.push([performance.now(), el.textContent.length]);
        });
        cadenceObserver.observe(document.body, {childList:true, characterData:true, subtree:true});""")
    append = card.append_reasoning if reasoning else card.append_text
    chunks = [chr(0x4E00 + i) * size for i in range(24)]
    for i, chunk in enumerate(chunks):
        if i:
            qtbot.wait(interval)
        card.viewer.page().runJavaScript("arrivals.push(performance.now())")
        append(chunk)
    expected = "".join(chunks)
    qtbot.waitUntil(lambda: js("document.querySelector('.v2-live-text')?.textContent") == expected, timeout=5000)
    samples, arrivals = js("[cadenceSamples, arrivals]")
    gaps = [b[0] - a[0] for a, b in zip(samples, samples[1:])]
    assert samples[-1][1] == len(expected)
    assert all(a[1] < b[1] for a, b in zip(samples, samples[1:]))
    assert not js("window._v2tw.buf.length")
    p95 = statistics.quantiles(gaps, n=20, method="inclusive")[-1]
    print(
        f"size={size} interval={interval} reasoning={reasoning} updates={len(samples)} "
        f"gap_p95={p95:.1f}ms max_gap={max(gaps):.1f}ms first={samples[0][0] - arrivals[0]:.1f}ms "
        f"drain={samples[-1][0] - arrivals[-1]:.1f}ms"
    )
    card.finish_streaming()


@pytest.mark.parametrize("mixed", [False, True])
def test_incremental_layout_growth(qtbot, stream_card, mixed):
    """单独测追加后的同步排版。记录每一步高度与末字符位置，便于跨构建比对。"""
    card, js = stream_card
    qtbot.waitUntil(lambda: not card.viewer._image.isNull(), timeout=10000)
    js("""
        window.layoutReady = false;
        requestAnimationFrame(() => requestAnimationFrame(() => { window.layoutReady = true; }));
    """)
    qtbot.waitUntil(lambda: js("window.layoutReady") is True, timeout=10000)
    result = js("""
        (() => {
            const box = document.createElement('div');
            box.style.cssText = 'position:fixed;left:0;top:0;width:421px;font-size:17px;line-height:24px;'
                + 'word-break:normal;visibility:visible';
            const node = document.createTextNode('');
            box.appendChild(node);
            document.body.appendChild(box);
            const range = document.createRange();
            const records = [];
            const from = performance.now();
            try {
                for (let n = 0; n < 400; n++) {
                    const part = MIXED && n % 7 === 0 ? ' A，。' : String.fromCharCode(0x4e00 + n).repeat(4);
                    node.appendData(part);
                    range.setStart(node, node.length - 1);
                    range.setEnd(node, node.length);
                    const last = range.getBoundingClientRect();
                    records.push([box.offsetHeight, last.left, last.top, last.width]);
                }
                const elapsed = performance.now() - from;
                // 用额外行内盒强制普通排版，在计时结束后核对相同文本的实际高度。
                const span = document.createElement('span');
                box.replaceChildren(span);
                span.appendChild(node);
                return JSON.stringify([elapsed, records, box.offsetHeight]);
            } finally { box.remove(); delete window.layoutReady; }
        })()
    """.replace("MIXED", json.dumps(mixed)), timeout_ms=30000)
    elapsed, records, reference_height = json.loads(result)
    assert len(records) == 400 and records[-1][0] > records[0][0]
    missing = [(i, row) for i, row in enumerate(records) if row[-1] <= 0]
    assert not missing, (len(missing), missing[:10])
    digest = hashlib.sha256(json.dumps(records).encode()).hexdigest()
    # 本版 Servo 的局部 Range 可能覆盖整个文本节点，另存发生换行的追加序号。
    assert reference_height == records[-1][0]
    wraps = [n for n in range(1, len(records)) if records[n][0] != records[n - 1][0]]
    assert len(wraps) > 1
    print("LAYOUT_RESULT", json.dumps(dict(mixed=mixed, ms=elapsed, geometry=digest, wraps=wraps)), flush=True)


def test_progress_reflows_on_wrap(qtbot, stream_card):
    card, js = stream_card
    view = card.viewer
    if not view.__dict__.get("_sparse_canvas") or js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
        pytest.skip("当前宿主或动效设置不使用逐帧进度")
    messages = []
    view.consoleMessage.connect(messages.append)
    try:
        card.append_text("正文" * 8)
        qtbot.waitUntil(lambda: view.page()._dom_text_len >= 16, timeout=5000)
        height = view._document_height
        card.append_text("中" * 180)
        qtbot.waitUntil(lambda: js("document.querySelector('.v2-live-text')?.textContent.length") == 196, timeout=5000)
        qtbot.waitUntil(lambda: view._document_height > height and view.page()._dom_text_len >= 196, timeout=5000)
        assert any("pywebview_progress:" in msg for msg in messages)
        card.finish_streaming()
    finally:
        view.consoleMessage.disconnect(messages.append)


def test_stream_summary_invalidates_on_external_change(stream_card):
    card, js = stream_card
    if not card.viewer.__dict__.get("_retained_frontier"):
        pytest.skip("当前宿主未启用正文增量计量")
    result = js("""(() => {
        const root = document.getElementById('content-placeholder');
        const prior = window._streamingActive;
        window._streamingActive = true;
        const text = document.createTextNode(' ');
        root.replaceChildren(text);
        const read = () => contentSummary(root, 'svg,table', 8, 400);
        const start = read();
        appendMeasuredText(text, '正文' + String.fromCodePoint(0x1F600));
        const fast = read() === start && start.solid && start.length === 5;
        root.appendChild(document.createElement('table'));
        appendMeasuredText(text, '字');
        const chart = read().length;
        text.data = '';
        root.lastChild.remove();
        const empty = read();
        window._streamingActive = prior;
        return [fast, chart, empty.length, empty.solid];
    })()""")
    assert result == [True, 406, 0, False]


def test_single_batch_and_finish_in_same_turn(qtbot, stream_card):
    """末包和完成信号连发时，完成态接续首帧，不能瞬间整段跳出或丢字。"""
    card, js = stream_card
    js("""window.cadenceSamples = [];
        (() => {
            const root = document.querySelector('#content-placeholder');
            window.cadenceObserver = new MutationObserver(() => cadenceSamples.push(root.textContent.trim()));
            cadenceObserver.observe(root, {childList:true, characterData:true, subtree:true});
        })();""")
    expected = "开头🌱和末尾都要完整。" * 24
    card.append_text(expected)
    card.finish_streaming()
    qtbot.waitUntil(lambda: js("cadenceSamples.at(-1)") == expected, timeout=5000)
    if not js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
        nonempty = [s for s in js("cadenceSamples") if s]
        assert len(set(nonempty)) >= 4
        assert all(b.startswith(a) for a, b in zip(nonempty, nonempty[1:]))
    assert not js("window._v2tw.buf.length")


@pytest.mark.parametrize("frame_ms", [62.5, 125])
def test_late_frames_preserve_long_final_reply_steps(stream_card, frame_ms):
    """以 16 Hz 和 8 Hz 推进实际排版页。慢帧不能把完成信号后的大段剩余正文挤成两次跳变。"""
    _, js = stream_card
    if js(
        "document.documentElement.hasAttribute('data-reduce-motion') || "
        "matchMedia('(prefers-reduced-motion: reduce)').matches"
    ):
        pytest.skip("当前设置关闭动效")
    frames = js(
        """((frameMs) => {
        const node = document.createElement('p');
        document.getElementById('content-placeholder').appendChild(node);
        node.setAttribute('data-block-wrapper', '');
        node.setAttribute('data-block-key', 'test-final');
        node.textContent = '已经可见' + '今天🌱'.repeat(60);
        beginTailReveal('content-placeholder', 'test-final', node);
        revealProse(node, 4, 'content-placeholder', 'test-final', undefined, true);
        const st = window._v2tw, start = st.last, samples = [];
        for (let i = 1; i <= 8 && st.buf.length; i++) {
            cancelAnimationFrame(st.raf);
            window._v2LiveStep(start + i * frameMs);
            samples.push(node.textContent);
        }
        node.remove();
        return samples;
    })("""
        + str(frame_ms)
        + ")"
    )
    expected = "已经可见" + "今天🌱" * 60
    assert len(set(frames)) >= 4
    assert all(expected.startswith(text) for text in frames)
    assert frames[-1] == expected
    assert not js("window._v2tw.buf.length")


def test_formatted_first_batch_keeps_emoji_intact(qtbot, stream_card):
    """首批源文本只露出一个字符，转成富文本后这个位置落在代理对中间。"""
    card, js = stream_card
    js("""window.cadenceSamples = [];
        window.cadenceObserver = new MutationObserver(() => {
            const strong = document.querySelector('.v2-live-text strong');
            if (strong) cadenceSamples.push(strong.textContent.length);
        });
        cadenceObserver.observe(document.body, {childList:true, characterData:true, subtree:true});""")
    card.append_text("**🌱**说明")
    qtbot.waitUntil(lambda: js("document.querySelector('.v2-live-text')?.textContent") == "🌱说明")
    assert set(js("cadenceSamples")) == {2}
    card.finish_streaming()


@pytest.mark.parametrize("prefix", ["文段开始。", "总价 $50。", "甲 | 乙。", "## 背景\n\n**说明**。"])
def test_visible_prose_after_markup(qtbot, stream_card, prefix):
    """正文前有结构化内容时，实际呈现的字形和 DOM 都须经历多个中间态。"""
    from PyQt5.QtGui import QImage, QPainter

    card, js = stream_card
    if js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
        pytest.skip("系统关闭动效")
    view = card.viewer
    card.append_text(prefix)
    qtbot.waitUntil(lambda: bool(js("document.body.innerText.includes('。')")), timeout=5000)
    qtbot.wait(200)
    js("""window.cadenceSamples=[];
        window.cadenceRoot = document.getElementById('content-placeholder');
        window.cadenceObserver = new MutationObserver(() => {
            const n = cadenceRoot.textContent.split('田').length - 1;
            if (n && n !== cadenceSamples.at(-1)) cadenceSamples.push(n);
        });
        cadenceObserver.observe(cadenceRoot, {childList:true, characterData:true, subtree:true});""")
    ink = []
    dark = bytes(int(x < 136) for x in range(256))

    def observe():
        if view._image.isNull():
            return
        surface = QImage(view._image.size(), QImage.Format_RGB32)
        surface.setDevicePixelRatio(view._image.devicePixelRatioF())
        surface.fill(0xFFFFFFFF)
        painter = QPainter(surface)
        painter.drawImage(0, 0, view._image)
        painter.end()
        image = surface.convertToFormat(QImage.Format_Grayscale8)
        pixels = image.constBits().asstring(image.sizeInBytes())
        ink.append(pixels.translate(dark).count(1))

    view.framePresented.connect(observe)
    try:
        for _ in range(5):
            card.append_text("田" * 10)
            qtbot.wait(100)
        qtbot.waitUntil(lambda: js("cadenceSamples.at(-1)") == 50, timeout=5000)
        qtbot.wait(150)
        counts = js("cadenceSamples")
    finally:
        view.framePresented.disconnect(observe)
        js("cadenceObserver.disconnect(); delete window.cadenceRoot; delete window.cadenceObserver; delete window.cadenceSamples;")
    print("正文步进", repr(prefix), len(counts), "像素变化", len(set(ink)), flush=True)
    assert counts == sorted(set(counts))
    assert len(counts) >= 10 and len(set(ink)) >= 8
    card.finish_streaming()


def test_prose_crosses_structured_boundary(qtbot, stream_card):
    """普通文本、结构化补丁、长尾和结束态连续交接，不得丢字或重放。"""
    card, js = stream_card
    chunks = ["开头。", "总价 $50。", "甲" * 470, "乙" * 60, "丙" * 18]
    for chunk in chunks:
        card.append_text(chunk)
        qtbot.wait(110)
    expected = "".join(chunks)
    qtbot.waitUntil(lambda: js("document.getElementById('content-placeholder').textContent.trim()") == expected)
    card.finish_streaming()
    qtbot.wait(350)
    assert js("document.getElementById('content-placeholder').textContent.trim()") == expected


@pytest.mark.parametrize("cold_finish", [True, False])
def test_plain_burst_visible_steps(qtbot, cold_finish):
    """首包和完成信号可以在骨架就绪前抵达。检查 Qt 收到的实际文字像素。"""
    import time

    card = MessageCard("assistant", animate_entry=False)
    card.resize(690, 500)
    card.show()
    card.ensure_rendered()
    view = card.viewer
    samples = []

    def frame():
        image = view._image
        if not image.isNull():
            # 透明背景下按文字的 alpha 累积，忽略透明黑的 RGB。
            samples.append((time.monotonic(), sum(image.constBits().asstring(image.sizeInBytes())[3::4])))

    try:
        if not cold_finish:
            qtbot.waitUntil(lambda: view._is_js_ready, timeout=10000)
        view.framePresented.connect(frame)
        text = "用户正在阅读普通正文" * 24
        card.start_streaming_anim()
        card.update_content(text)
        if cold_finish:
            card.finish_streaming()
        qtbot.waitUntil(lambda: view._is_js_ready, timeout=10000)
        js = view._run_js_sync
        qtbot.waitUntil(lambda: text in (js("document.body.innerText") or ""), timeout=5000)
        qtbot.wait(300)
        if js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
            pytest.skip("系统关闭动效")
        peak = max(n for _, n in samples)
        steps = [(t, n) for t, n in samples if 0.02 * peak < n < 0.98 * peak]
        duration = round((steps[-1][0] - steps[0][0]) * 1000) if steps else 0
        print("正文步进", cold_finish, len(set(n for _, n in steps)), duration, js("window._v2tw.key"), flush=True)
        assert js("window._v2tw.key")
        assert len(set(n for _, n in steps)) >= 6
        if not cold_finish:
            card.finish_streaming()
    finally:
        card.cleanup()
        card.close()
        card.deleteLater()


def test_summary_stream_and_expand(qtbot, compact_output_plugin, stream_card):
    """首帧、分包续写、工具切块和展开均使用真实的消息卡与页面。"""
    card, js = stream_card
    assert card.viewer._tool_compact_mode
    js("""window.cadenceSamples = [];
        window.cadenceObserver = new MutationObserver(() => {
            const node = document.querySelector('.v2-live-text.think-compact');
            if (node) cadenceSamples.push(node.textContent);
        });
        cadenceObserver.observe(document.body, {childList:true, characterData:true, subtree:true});""")
    titles = ["Refining release forwarding", "Checking Studio association", "核对拖拽行为"]
    for part in (
        "*",
        "*Refining release",
        " forwarding*",
        "*\n\n**Checking Studio",
        " association**",
        "\n\n**核对拖拽行为**",
    ):
        card.append_reasoning(part)
        qtbot.wait(65)
    live = "document.querySelector('.v2-live-text.think-compact')?.textContent"
    qtbot.waitUntil(lambda: js(live) == "\n".join(titles), timeout=5000)
    samples = js("cadenceSamples")
    assert samples and all("*" not in text for text in samples)
    assert all(b.startswith(a) for a, b in zip(samples, samples[1:]))
    card.update_tool_streaming("t1", "read", {"path": "studio.py"})
    button = "document.querySelector('.think-sections .cm-collapsible__summary')"
    qtbot.waitUntil(lambda: bool(js(button + "?.textContent.includes('3 段')")), timeout=5000)
    assert not js("document.querySelector('.v2-live-text.think-compact') != null")
    body = "document.querySelector('.think-sections .cm-collapsible__body')"
    assert js(body + ".offsetHeight === 0") is True
    js(button + ".click()")
    qtbot.waitUntil(lambda: js(button + ".getAttribute('aria-expanded')") == "true")
    qtbot.waitUntil(lambda: js(body + ".offsetHeight > 50") is True)
    assert js("Array.from(document.querySelectorAll('.think-section'), n => n.textContent)") == titles
    js(button + ".click()")
    qtbot.waitUntil(lambda: js(body + ".offsetHeight === 0") is True)
    js(button + ".click()")
    qtbot.waitUntil(lambda: js(body + ".offsetHeight > 50") is True)
    card.finish_tool_streaming("t1", "read", {"path": "studio.py"})
    card.append_tool_result("read", {"path": "studio.py"}, result="已核对", tool_call_id="t1")
    card.append_text("已完成。")
    card.finish_streaming()
    qtbot.waitUntil(lambda: bool(js("document.body.textContent.includes('已完成。')")))
    assert js("document.querySelectorAll('.think-sections').length") == 1
    assert js(button + ".getAttribute('aria-expanded')") == "true"
    assert js(body + ".offsetHeight > 50") is True


def test_live_node_switches_container_even_when_block_key_matches(stream_card):
    """相同块键先后出现在正文和工具区时，不能把增量写进另一个容器。"""
    _, js = stream_card
    result = js("""(() => {
        const a = document.getElementById('content-placeholder');
        const b = document.getElementById('tool-content');
        const row = '<div data-block-wrapper data-block-key="shared"></div>';
        a.innerHTML = b.innerHTML = row;
        const first = _v2LiveNode(a.id, 'shared');
        _v2LiveAppendNow(b.id, 'shared', '工具', true);
        _v2LiveAppendNow(a.id, 'shared', '正文', false);
        b.removeChild(b.firstChild);
        return [first === a.firstChild, a.textContent, _v2LiveNode(b.id, 'shared') === null];
    })()""")
    assert result == [True, "正文", True]


def test_rich_reveal_reuses_content_measurement(stream_card):
    """在格式化节点里逐字写入时沿用已有统计，结构变化后立即重算。"""
    card, js = stream_card
    if not card.viewer.__dict__.get("_retained_frontier"):
        pytest.skip("当前宿主未启用正文增量计量")
    result = js("""(() => {
        const root = document.getElementById('content-placeholder');
        const prior = window._streamingActive;
        window._streamingActive = true;
        root.innerHTML = '<div data-block-wrapper data-block-key="x"><strong>甲</strong><em>乙</em></div>';
        const read = () => contentSummary(root, 'svg,table', 8, 400);
        const first = read();
        const add = text => {
            const node = root.querySelector('strong').firstChild;
            _v2tw.richTargets = [{node, remaining:text.length}];
            _v2LiveAppendNow(root.id, 'x', text, false);
        };
        add('A🍊');
        const second = read();
        root.appendChild(document.createElement('table'));
        add('丙');
        const third = read();
        window._streamingActive = prior;
        return [first === second, second.length, third.length, root.textContent];
    })()""")
    assert result == [True, 5, 406, "甲A🍊丙乙"]


def test_solid_count_rechecks_moved_and_reclassified_elements(stream_card):
    """达到权重上限后，已计入的节点发生移除、换类、跨容器移动也必须立即反映。"""
    _, js = stream_card
    result = js("""(() => {
        const root = document.getElementById('content-placeholder');
        const prior = window._streamingActive;
        window._streamingActive = true;
        const read = (selector='.chart', cap=8) => contentSummary(root, selector, cap, 400);
        root.innerHTML = '<i class="chart"></i>'.repeat(10);
        let scans = 0;
        const query = root.querySelectorAll;
        root.querySelectorAll = function(s) { scans++; return query.call(this, s); };
        try {
            const lengths = [read().length];
            for (let i=0; i<10; i++) {
                root.appendChild(document.createTextNode('写'));
                lengths.push(read().length);
            }
            const count = scans;
            document.createElement('div').appendChild(root.firstChild);
            root.firstChild.remove();
            root.firstChild.className = 'former';
            lengths.push(read().length, read('.former').length, read('.chart', 3).length);
            root.replaceChildren();
            lengths.push(read().length, read().solid);
            return [lengths, count, typeof WeakRef === 'function'];
        } finally {
            delete root.querySelectorAll;
            window._streamingActive = prior;
        }
    })()""")
    lengths, scans, weak_refs = result
    assert lengths == [*range(3200, 3211), 2810, 410, 1210, 0, False]
    if weak_refs:
        assert scans == 1
