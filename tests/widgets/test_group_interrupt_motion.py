"""用户正在收起工具组时停止回复，终态必须与首次上报的布局一致。"""

from tests.widgets.test_group_interaction import group_js  # noqa: F401


def test_stop_during_manual_collapse_commits_final_layout(group_js):  # noqa: F811
    # 使用同一条 JS 任务精确复现收到停止信号时手动折叠还没走完的状态。
    assert group_js("""
        (() => {
            headerButton.click();
            document.documentElement.removeAttribute('data-reduce-motion');
            window._dfxMotion = {matches:false};
            headerButton.click();
            const wasMoving = foldFrames.has(groupPanel) && groupPanel.offsetHeight > 0;
            regroup('执行中', true);
            const stillMoving = foldFrames.has(groupPanel);
            _applyMessageGroups([[0, 1, false, '已停止']], false, 'focus-summary', true);
            return [wasMoving, stillMoving, groupPanel.offsetHeight, foldFrames.size, foldFrame,
                    groupPanel.hasAttribute('data-fold-motion'), groupPanel.hasAttribute('data-group-hidden')];
        })()
    """) == [True, True, 0, 0, 0, False, True]
    # 停止只能终止当时的运动，后续点击仍有正常动效。
    assert group_js("""
        (() => {
            headerButton.click();
            return headerButton.getAttribute('aria-expanded') === 'true' && foldFrames.has(groupPanel);
        })()
    """)


def test_stop_respects_manual_open_without_clipping_the_panel(group_js):  # noqa: F811
    # 同一模式下保留手动展开选择，移除尚为零的过渡高度。
    assert group_js("""
        (() => {
            document.documentElement.removeAttribute('data-reduce-motion');
            window._dfxMotion = {matches:false};
            headerButton.click();
            const wasMoving = foldFrames.has(groupPanel);
            _applyMessageGroups([[0, 1, false, '已停止']], false, 'compact', true);
            return [wasMoving, headerButton.getAttribute('aria-expanded'), groupPanel.offsetHeight,
                    foldFrames.size, foldFrame, groupPanel.style.getPropertyValue('--dfx-fold-height')];
        })()
    """) == [True, "true", 90, 0, 0, ""]


def test_expanded_summary_remains_visible_until_user_folds_group(group_js):  # noqa: F811
    assert group_js("""
        (() => {
            _applyMessageGroups([[0, 1, true, '执行中']], true, 'compact');
            const thinking = groupPanel.querySelector('[data-block-wrapper]');
            thinking.className = 'cm-collapsible think-sections';
            thinking.innerHTML = '<button class="cm-collapsible__summary">思考摘要</button>' +
                '<div class="cm-collapsible__body" style="height:0"><p>定位问题</p></div>';
            thinking.querySelector('button').click();
            const body = thinking.querySelector('.cm-collapsible__body');
            const opened = body.offsetHeight > 0;
            regroup('正文开始', true);
            const streaming = body.offsetHeight > 0;
            regroup('已完成', false);
            const finished = body.offsetHeight > 0;
            headerButton.click();
            regroup('已完成', false);
            return [opened, streaming, finished, body.offsetHeight, headerButton.getAttribute('aria-expanded')];
        })()
    """) == [True, True, True, 0, "false"]
