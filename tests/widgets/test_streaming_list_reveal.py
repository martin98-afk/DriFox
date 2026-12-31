"""逐帧追加格式化列表时保留既有条目、可见文字和剩余动画。"""

import json

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.perf.test_servo_stream_cadence import stream_card  # noqa: F401

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")


@pytest.mark.parametrize("reduced", [True, False])
def test_pending_list_rows_keep_text_progress_and_identity(qtbot, stream_card, reduced):  # noqa: F811
    card, js = stream_card
    card.append_text("".join(f"- **检查** {i} 项描述 `flag_{i}` 🌿\n" for i in range(50)))
    qtbot.waitUntil(
        lambda: js("document.querySelectorAll('.v2-live-text li').length === 50 && !window._v2tw.buf.length") is True,
        timeout=8000,
    )
    # 一次脚本内固定消费前两个字，模拟仍有两行在逐字显示时再次追加。
    result = js(
        r"""((reduced) => {
            const live = document.querySelector('.v2-live-text');
            const key = live.closest('[data-block-key]').getAttribute('data-block-key');
            const st = window._v2tw;
            const original = window._dfxMotion;
            const update = html => window._v2LiveTailHtml('content-placeholder', key, html, true, 'list');
            const initial = live.innerHTML.split('</ul>')[0];
            const next = initial + '<li><strong>逐字显示</strong> 🌿 <code>flag</code></li>\n';
            const final = next + '<li>最后一行</li>\n<li>补充</li>\n</ul>';
            const top = live.querySelector('li strong');
            const range = document.createRange();
            range.selectNodeContents(top);
            try {
                window._dfxMotion = {matches: reduced};
                update(next + '<li>最后</li>\n</ul>');
                const target = live.querySelector('li:nth-child(51) strong').firstChild;
                if (!reduced) {
                    const text = st.buf.slice(0, 2);
                    st.buf = st.buf.slice(2);
                    window._v2LiveAppendNow(st.cid, st.key, text, false);
                }
                const before = target.data;
                update(final);
                const retained = target.isConnected && target.data === before && range.toString() === '检查';
                const pending = !!st.buf && st.richTargets.every(t => t.node.isConnected);
                window._v2LiveFlush();
                const complete = live.innerHTML === final && !st.richTargets.length && !st.buf;
                // 早期文字改写使前缀失效，必须回到整段替换。
                const changed = final.replace('检查', '修改');
                update(changed);
                window._v2LiveFlush();
                return [before, retained, pending, complete, !top.isConnected && live.innerHTML === changed];
            } finally {
                window._dfxMotion = original;
            }
        })("""
        + json.dumps(reduced)
        + ")"
    )
    assert result == ["逐字显示" if reduced else "逐字", True, not reduced, True, True]


def test_height_report_only_marks_an_active_reveal(qtbot, stream_card):  # noqa: F811
    card, js = stream_card
    card.append_text("开头段落。")
    qtbot.waitUntil(lambda: js("document.querySelector('.v2-live-text')?.textContent") == "开头段落。")
    view = card.viewer
    messages = []
    view.consoleMessage.connect(messages.append)
    try:
        # 分别在动画有积压和队列排空的同一帧读取高度，避免等待实际帧间隔造成竞态。
        assert js("""
            (() => {
                const live = document.querySelector('.v2-live-text');
                const key = live.closest('[data-block-key]').getAttribute('data-block-key');
                const motion = window._dfxMotion;
                try {
                    window._dfxMotion = {matches: false};
                    window._v2LiveAppend('content-placeholder', key, '继续。'.repeat(100), false);
                    reportHeight();
                    window._v2LiveFlush();
                    reportHeight();
                    return true;
                } finally {
                    window._dfxMotion = motion;
                }
            })()
        """)
        # JS 结果与 console 通知分开投递。等两份高度报告到齐再检查同一帧内的状态转换。
        qtbot.waitUntil(lambda: sum("pywebview_height:" in m for m in messages) >= 2, timeout=2000)
        reports = [m.split("pywebview_height:")[1].split("|") for m in messages if "pywebview_height:" in m]
        assert any(len(row) == 9 and row[8] == "1" and int(row[4]) < 200 for row in reports), reports
        assert any(len(row) == 8 and int(row[4]) >= 300 for row in reports), reports
        assert not view.page()._revealing_text
    finally:
        view.consoleMessage.disconnect(messages.append)
