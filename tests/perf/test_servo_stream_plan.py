"""对照普通排版与预塑形，核对每次追加的几何和真实消息卡的揭示过程。"""

import json
import os

import pytest

from tests.perf.test_servo_stream_cadence import stream_card  # noqa: F401

pytestmark = [pytest.mark.perf, pytest.mark.skipif(os.getenv("DRIFOX_STREAM_PLAN") == "0", reason="已关闭预塑形")]


def _hits(view, marker="流式塑形复用"):
    output = getattr(view._process, "stderr", "") + view._stderr
    return output.count(marker)


def test_plan_geometry(stream_card, qtbot):
    card, js = stream_card
    view = card.viewer
    if not view.__dict__.get("_stream_plan") and not os.getenv("DRIFOX_STREAM_PLAN"):
        pytest.skip("当前宿主没有启用预塑形")
    assert js("!!window._dfxStreamPlan")
    qtbot.waitUntil(lambda: not view._image.isNull(), timeout=10000)
    js("""
        window.planMeasure = function(prepared, suffix, mixed=false) {
            const box = document.createElement('div');
            box.style.cssText = 'position:fixed;left:0;top:0;width:421px;font-size:17px;line-height:24px;'
                + 'word-break:normal;visibility:visible';
            const node = document.createTextNode('');
            box.appendChild(node);
            document.body.appendChild(box);
            const range = document.createRange();
            const records = [];
            const body = (mixed === 1 ? '开始。' : '')
                + (mixed === 2 ? '山川日月，天地。' : '山川日月天地玄黄').repeat(200) + suffix;
            const from = performance.now();
            try {
                if (prepared === 1) box.style.setProperty('--dfx-stream-plan', body);
                if (prepared === 2) box.style.setProperty('--dfx-live-tail', '1');
                for (let n = 0; n < 400; n++) {
                    node.appendData(body.slice(n * 4, n * 4 + 4));
                    range.setStart(node, node.length - 1);
                    range.setEnd(node, node.length);
                    const last = range.getBoundingClientRect();
                    records.push([box.offsetHeight, last.left, last.top, last.width]);
                }
                const elapsed = performance.now() - from;
                node.replaceData(14, 1, '变');
                box.style.width = '319px';
                records.push([box.offsetHeight, box.innerText]);
                return JSON.stringify([elapsed, records]);
            } finally { box.remove(); }
        }
    """)
    live = bool(view.__dict__.get("_live_tail"))
    times = [[], [], []]
    joins = hits = compact = 0
    for i, suffix in enumerate("甲乙丙"):
        order = (i, (i + 1) % 3, (i + 2) % 3) if live else (i % 2, 1 - i % 2)
        for prepared in order:
            elapsed, records = json.loads(js(f"planMeasure({prepared}, '{suffix}')", timeout_ms=30000))
            if not any(times):
                reference = records
                assert records[-2][0] > records[0][0] and all(row[-1] > 0 for row in records[:-1])
            assert records == reference
            times[prepared].append(elapsed)
            if os.getenv("DRIFOX_STREAM_TRACE") == "1":
                qtbot.wait(20)
                joins = max(joins, _hits(view, "流式尾段拼接"))
                compact = max(compact, _hits(view, "封闭行合并"))
                hits = max(hits, _hits(view))
    qtbot.wait(60)
    print("PLAN_RESULT", json.dumps(dict(
        normal=times[0], prepared=times[1], tail=times[2], trace_hits=hits, trace_joins=joins, trace_lines=compact
    )), flush=True)
    if os.getenv("DRIFOX_STREAM_TRACE") == "1":
        assert hits
        if live:
            assert joins
        if os.getenv("DRIFOX_ASSERT_COMPACT_LINES") == "1":
            assert view._compact_lines and compact
    for pattern in ((1, 2) if live else ()):
        times = []
        for prepared in (0, 2):
            elapsed, records = json.loads(js(f"planMeasure({prepared}, '甲', {pattern})", timeout_ms=30000))
            if prepared == 0:
                mixed_reference = records
            else:
                assert mixed_reference == records
            times.append(elapsed)
        qtbot.wait(30)
        # 进程日志只保留尾部，密集标点不能沿用上一组的命中记录。
        mixed_hits = _hits(view, "混排断点复用") if pattern == 1 else None
        print("MIXED_RESULT", json.dumps(dict(pattern=pattern, normal=times[0], tail=times[1], hits=mixed_hits)), flush=True)
        if pattern == 1 and os.getenv("DRIFOX_STREAM_TRACE") == "1" and view.__dict__.get("_session_rows"):
            assert mixed_hits


def test_plan_reveal(stream_card, qtbot):
    card, js = stream_card
    if js("matchMedia('(prefers-reduced-motion: reduce)').matches"):
        pytest.skip("系统关闭动效")
    if not card.viewer.__dict__.get("_stream_plan") and not os.getenv("DRIFOX_STREAM_PLAN"):
        pytest.skip("当前宿主没有启用预塑形")
    assert js("!!window._dfxStreamPlan")
    js("""
        window.cadenceSamples = [];
        window.cadenceObserver = new MutationObserver(() => {
            const live = document.querySelector('.v2-live-text');
            if (live && live.textContent !== cadenceSamples.at(-1)?.[0]) {
                const r = document.createRange();
                r.selectNodeContents(live);
                cadenceSamples.push([live.textContent, r.toString(), live._dfxPlanEnd || 0]);
            }
        });
        cadenceObserver.observe(document.body, {childList:true, characterData:true, subtree:true});
    """)
    body = "山川日月天地玄黄" * 24
    card.append_text(body)
    qtbot.waitUntil(lambda: js("cadenceSamples.at(-1)?.[0]") == body, timeout=6000)
    samples = js("cadenceSamples")
    print("REVEAL_RESULT", [len(t) for t, _, _ in samples], "复用记录", _hits(card.viewer), flush=True)
    assert len(samples) >= 3 and any(end == len(body) for _, _, end in samples[:-1]) and not samples[-1][2]
    assert all(body.startswith(t) and t == selected for t, selected, _ in samples)
    assert all(len(a[0]) < len(b[0]) for a, b in zip(samples, samples[1:]))
    if os.getenv("DRIFOX_STREAM_TRACE") == "1":
        assert _hits(card.viewer)
    card.finish_streaming()
