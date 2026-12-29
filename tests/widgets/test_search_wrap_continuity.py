"""真实网页内连续按 Enter 和 Shift+Enter，跨越首尾时不重排长日志。"""

import pytest

from plugins.qt_frontend.widgets.message_search import search_highlight_script
from tests.widgets.test_message_search import search_page  # noqa: F401


@pytest.mark.parametrize("start", [1199, 0, -1])
def test_wrap_around_keeps_plain_log_marks(search_page, start):  # noqa: F811
    load, js = search_page
    load("<p>" + "🐾 log " * 1200 + "</p>")
    js(search_highlight_script("log", start))
    js("window.lastHit = document.querySelector('mark')")
    for index in (0, 1, 0, 1199, 1198, 1199):
        assert js(search_highlight_script("log", index)) is not None
        assert (
            js("""(() => {
            const hits = document.querySelectorAll('mark');
            const active = document.querySelectorAll('[data-dfx-find-active]');
            if (!lastHit.isConnected || hits.length > 256 || active.length !== 1) return -1;
            const r = document.createRange();
            r.selectNodeContents(document.querySelector('p'));
            r.setEndBefore(active[0]);
            return r.toString().split('log').length - 1;
        })()""")
            == index
        )

    # 同步替换正文时旧编号必须立即失效，不能保留已被删除的尾部位置。
    assert js("document.querySelector('p').prepend('log ');" + search_highlight_script("log", 0)) is not None
    assert js("!lastHit.isConnected && document.querySelector('p').firstChild.hasAttribute('data-dfx-find-active')")
    js(search_highlight_script("", -1))
    assert js("document.querySelector('p').textContent === 'log ' + '🐾 log '.repeat(1200)")


def test_search_step_hide_before_first_animation_and_mid_step(qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.message_search import MessageSearchBar

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    bar = MessageSearchBar()
    qtbot.addWidget(bar)
    bar.resize(470, 42)
    bar.show_search("日志")
    bar.set_result_count(5, 1)
    step = bar.next_button
    bar.hide()
    assert step._flash is None
    bar.show()
    step.confirm_step()
    assert step._flash is not None and step._flash.state()
    bar.hide()
    assert not step._flash.state() and step._level == 0
    # 清理期间即使实例字典里的动画已释放，Qt 再派发隐藏也应安全。
    del step._flash
    bar.show()
    bar.hide()
    assert step._flash is None
