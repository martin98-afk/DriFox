"""真实 Servo 上输入拼音，计入一次完整的候选更新和同步排版。"""

from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.widgets.test_start_page_result_reuse import catalog, start_page  # noqa: F401

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


def test_search_preedit(catalog):  # noqa: F811
    _, js = catalog
    samples = js("""(() => {
        let samples = [];
        for(let i=0; i<10; i++) {
            findText('工具');
            void panel.offsetHeight;
            const t=performance.now();
            box.dispatchEvent(new Event('compositionstart'));
            for(const word of ['g','go','gon','gong','gongj','gongju']) {
                findText(word);
                void panel.offsetHeight;
            }
            const confirmed=performance.now();
            box.value='工具 11';
            box.dispatchEvent(new Event('compositionend'));
            box.dispatchEvent(new Event('input'));
            if (!current().offsetHeight || current().title!=='工具 11') return null;
            samples.push([confirmed-t,performance.now()-t]);
        }
        return samples;
    })()""")
    assert samples and len(samples) == 10
    preedit, total = zip(*samples[1:])
    print(
        f"600 项工作台，六次组字 {median(preedit):.2f} ms，含确认中位 {median(total):.2f} ms，最大 {max(total):.2f} ms"
    )


def test_manager_open(catalog):  # noqa: F811
    _, js = catalog
    samples = js("""(() => {
        let samples = [];
        key('Escape');
        for(let i=0; i<4; i++) {
            const t=performance.now();
            document.getElementById('manageBtn').click();
            const list=document.getElementById('mgrList');
            if (!list.firstElementChild.offsetHeight) return null;
            const opened=performance.now();
            document.getElementById('mgrDone').click();
            if (!document.getElementById('grid').offsetHeight) return null;
            samples.push([opened-t,performance.now()-opened]);
        }
        return samples;
    })()""")
    assert samples and len(samples) == 4
    opening, closing = zip(*samples)
    print(f"600 项管理插件，首次 {opening[0]:.2f} ms，再次 {median(opening[1:]):.2f} ms，返回 {median(closing):.2f} ms")


def test_grid_catalog_refresh(catalog):  # noqa: F811
    _, js = catalog
    samples = js("""(() => {
        key('Escape');
        const grid=document.getElementById('grid');
        const entries=Array.from({length:600},(_,i)=>({key:'workbench:'+i,title:'插件 '+i,id:String(i)}));
        const raw=JSON.stringify({entries});
        const times=[];
        for(let i=0; i<6; i++) {
            const t=performance.now();
            window.__startApplyState(raw);
            if (!grid.offsetHeight || grid.children.length!==600 || !grid.firstElementChild.textContent) return null;
            times.push(performance.now()-t);
        }
        return times;
    })()""")
    assert samples and len(samples) == 6
    print(f"600 项插件清单刷新，中位 {median(samples[1:]):.2f} ms，最大 {max(samples[1:]):.2f} ms")
