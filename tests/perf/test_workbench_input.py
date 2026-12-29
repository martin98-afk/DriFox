"""真实 Servo 上输入拼音，计入一次完整的候选更新和同步排版。"""

from statistics import median

import pytest

from tests.widgets.test_start_page_result_reuse import catalog, start_page  # noqa: F401

pytestmark = pytest.mark.perf


def test_search_preedit(catalog):  # noqa: F811
    _, js = catalog
    samples = js("""(() => {
        let samples = [];
        for(let i=0; i<10; i++) {
            findText('工具');
            const t=performance.now();
            box.dispatchEvent(new Event('compositionstart'));
            for(const word of ['g','go','gon','gong','gongj','gongju']) {
                findText(word);
                void panel.offsetHeight;
            }
            box.value='工具 11';
            box.dispatchEvent(new Event('compositionend'));
            box.dispatchEvent(new Event('input'));
            if (!current().offsetHeight || current().title!=='工具 11') return null;
            samples.push(performance.now()-t);
        }
        return samples;
    })()""")
    assert samples and len(samples) == 10
    print(f"600 项工作台，六次组字到确认，中位 {median(samples[1:]):.2f} ms，最大 {max(samples[1:]):.2f} ms")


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
            samples.push(performance.now()-t);
            document.getElementById('mgrDone').click();
            void document.getElementById('grid').offsetHeight;
        }
        return samples;
    })()""")
    assert samples and len(samples) == 4
    print(f"600 项管理插件，首次 {samples[0]:.2f} ms，再次 {median(samples[1:]):.2f} ms")
