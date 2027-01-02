"""真实 Servo 消息骨架内的历史分组、流式追写与手动开合。"""

import pytest

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer


@pytest.fixture
def group_js(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    viewer = CodeWebViewer()
    qtbot.addWidget(viewer)
    viewer.resize(640, 500)
    viewer.show()
    qtbot.waitUntil(lambda: viewer._is_js_ready)
    js = viewer._run_js_sync
    assert js("""
        (() => {
            const root = document.getElementById('content-placeholder');
            root.innerHTML = '<div data-block-wrapper data-block-kind="tool" style="height:90px">操作</div>' +
                '<div data-block-wrapper data-block-kind="text">正文</div>';
            window.regroup = (label, live) => _applyMessageGroups([[0, 1, false, label]], live, 'compact');
            window.panelReads = 0;
            const rect = Element.prototype.getBoundingClientRect;
            Element.prototype.getBoundingClientRect = function() {
                if (this.classList.contains('dfx-group-body')) panelReads++;
                return rect.call(this);
            };
            regroup('检查中', true);
            window.headerButton = root.firstElementChild;
            window.groupPanel = headerButton.nextElementSibling;
            return groupPanel.hasAttribute('data-group-hidden');
        })()
    """)
    return js


def test_late_first_frame_keeps_a_visible_step_without_restarting(group_js):
    # 模拟点击后首个合成时隙已晚于整个短距离动效。下一帧应直接收尾。
    assert group_js("""
        (() => {
            document.documentElement.classList.add('dfx-full-card');
            document.documentElement.removeAttribute('data-reduce-motion');
            window._dfxMotion = {matches:false};
            function tick(now) {
                cancelAnimationFrame(foldFrame);
                stepFolds(now);
                return groupPanel.offsetHeight;
            }
            const frames = [];
            for (const opened of [true, false]) {
                headerButton.click();
                const start = foldFrames.get(groupPanel).start;
                const middle = tick(start + 160);
                frames.push(middle > 1 && middle < 89, tick(start + 177), foldFrames.size);
            }
            return frames;
        })()
    """) == [True, 90, 0, True, 0, 0]


def test_initial_collapsed_groups_skip_geometry(group_js):
    assert group_js("panelReads") == 0


def test_native_reduced_motion_and_manual_open_survive_updates(group_js):
    assert group_js("""
        (() => {
            const summary = headerButton.querySelector('.dfx-group-label');
            const overview = headerButton.querySelector('.dfx-group-overview');
            headerButton.click();
            const motion = foldFrames.size;
            regroup('已完成', false);
            return [motion, groupPanel.hasAttribute('data-group-hidden'), headerButton.title,
                    summary.isConnected, overview.isConnected, summary.textContent];
        })()
    """) == [0, False, "已完成", True, True, "已完成"]
    assert group_js("headerButton.click(); groupPanel.hasAttribute('data-group-hidden')")


def test_fold_ignores_zero_frame_and_reverses_without_flashing(group_js):
    # 同一任务推进 Servo 动画时钟，覆盖点击同拍回调、迟到帧以及连续反向。
    assert group_js("""
        (() => {
            document.documentElement.classList.add('dfx-full-card');
            document.documentElement.removeAttribute('data-reduce-motion');
            window._dfxMotion = {matches:false};
            const root = document.getElementById('content-placeholder');
            root.innerHTML = '<div class="cm-collapsible think-block" data-expanded="false">' +
                '<button class="cm-collapsible__summary">思考</button>' +
                '<div class="cm-collapsible__body"><div style="height:256px"></div></div></div>';
            window._streamingActive = false;
            const button = root.querySelector('button'), body = button.nextElementSibling;
            function tick(ms) {
                cancelAnimationFrame(foldFrame);
                stepFolds(foldFrames.get(body).start + ms);
                return body.offsetHeight;
            }
            button.click();
            const first = tick(1), middle = tick(250);
            const opacity = getComputedStyle(body).opacity;
            button.click();
            const continuous = body.offsetHeight === middle && getComputedStyle(body).opacity === opacity;
            button.click();
            button.click();
            tick(250);
            tick(270);
            const closed = [body.offsetHeight, button.getAttribute('aria-expanded'), foldFrames.size];
            window._streamingActive = true;
            button.click();
            body.firstElementChild.style.height = '320px';
            return [first, middle, +opacity > 0 && +opacity < 1, continuous, ...closed,
                    body.offsetHeight, button.getAttribute('aria-expanded'), foldFrames.size];
        })()
    """) == [0, 128, True, True, 0, "false", 0, 320, "true", 0]
