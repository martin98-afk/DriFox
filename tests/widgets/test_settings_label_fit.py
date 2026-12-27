"""用本地 Servo 验证长列表测宽、标题回填、缩放和搜索高亮。"""

import pytest

from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


@pytest.fixture
def js(qtbot):
    models = {"type": "models", "key": "models", "items": [{"name": "initial", "enabled": True}]}
    page = SettingsWebPage({"sections": [{"rows": [models]}]}, values_provider=dict, writers={})
    qtbot.addWidget(page)
    page.resize(675, 460)
    page.show()
    qtbot.waitUntil(lambda: bool(page._view and page._committed_height), timeout=10000)

    def evaluate(script):
        results = []
        page._view.runJavaScript("(()=>{" + script + "})()", results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    yield evaluate
    page.hide()
    page._view.shutdownRenderer()


def test_many_labels_refit_only_changed_rows(js):
    assert js("""
        const rows = Array.from({length:80}, (_,i) => ({
            name:'test-'+i+'-'+ 'abcdefghi'.repeat(7) + '-keyword', enabled:true
        }));
        window.__setModels(rows);
        const root = document.getElementById('root');
        const names = Array.from(root.querySelectorAll('.model-name'));
        const nodes = names.map(n=>n.firstChild);
        fitAll(root);
        return [names.length, names.every((n,i)=>n.firstChild===nodes[i]),
            names.every(n=>n.textContent.endsWith('…') && n.scrollWidth<=n.clientWidth+1)];
    """) == [80, True, True]
    assert js("""
        const root = document.getElementById('root'), [n,sibling] = root.querySelectorAll('.model-name');
        const original = sibling.firstChild;
        n.setAttribute('data-query','KEYWORD');
        fitAll(root);
        const mark = n.querySelector('mark');
        fitAll(root);
        return [mark && mark.textContent, n.querySelector('mark')===mark, sibling.firstChild===original,
            n.getAttribute('data-full').startsWith('test-')];
    """) == ["keyword", True, True, True]


def test_title_refits_on_theme_width_and_unicode_query(js):
    assert js("""
        const root = document.getElementById('root'), n = document.createElement('div');
        const full = '甲'.repeat(40) + '🪐' + 'a'.repeat(11) + 'needle';
        n.style.cssText='white-space:nowrap;overflow:hidden;width:120px';
        n.id='fit-probe';
        n.setAttribute('data-fit','');
        n.textContent=full;
        root.appendChild(n);
        fitAll(root);
        const count = n.textContent.length;
        window.__applyTheme(document.getElementById('theme').textContent + '#fit-probe{font-size:26px}', 'light');
        const shorter = n.textContent.length < count;
        const textNode = n.firstChild;
        window.__applyTheme(document.getElementById('theme').textContent, 'light');
        if (n.firstChild !== textNode) return '重复的主题通知重建了文本';
        n.style.width='360px';
        n.setAttribute('data-query','needle');
        fitAll(root);
        const highlighted = n.querySelector('mark');
        const context = n.textContent.startsWith('…🪐');
        n.style.width='3000px';
        n.setAttribute('data-query','');
        fitAll(root);
        return [shorter, context, highlighted && highlighted.textContent, n.textContent===full, !n.querySelector('mark')];
    """) == [True, True, "needle", True, True]


def test_bulk_fit_avoids_repeated_layout_and_keeps_real_width(js):
    assert js(r"""
        const root = document.getElementById('root');
        window.__setModels(Array.from({length:80}, (_,i)=>({
            name:'model-'+i+'-'+('设置🪐 example-').repeat(8), enabled:true
        })));
        const names = [...root.querySelectorAll('.model-name')];
        const observer = new MutationObserver(()=>{});
        observer.observe(root, {childList:true, characterData:true, subtree:true});
        fitAll(root, true);
        const writes = observer.takeRecords().length;
        observer.disconnect();
        const valid = names.every(n=>n.textContent.endsWith('…') &&
            n.textContent.length > 10 && n.scrollWidth<=n.clientWidth+1 &&
            !/[\uD800-\uDBFF]…/.test(n.textContent));
        return [valid, writes<=names.length*4];
    """) == [True, True]


def test_color_only_switch_retains_text_and_highlights(js):
    assert js("""
        const n = document.querySelector('.model-name'), css = document.getElementById('theme').textContent;
        n.setAttribute('data-query','init');
        fitAll(document.getElementById('root'));
        const mark = n.querySelector('mark');
        window.__applyTheme(css + '#root .model-name{color:rgb(8,78,75)}', 'light');
        return !!mark && mark===n.querySelector('mark') && getComputedStyle(n).color==='rgb(8, 78, 75)';
    """)


def test_bulk_resize_does_not_replace_unchanged_fragments(js):
    assert js("""
        const root = document.getElementById('root');
        const nodes = Array.from({length:12}, () => {
            const n = document.createElement('div');
            n.style.cssText='white-space:nowrap;overflow:hidden;width:132px';
            n.setAttribute('data-fit','');
            n.textContent='混合标题 test 🐾 '.repeat(7);
            root.appendChild(n);
            return n;
        });
        fitAll(root);
        const first = nodes.map(n=>n.firstChild);
        const before = nodes[0].textContent;
        nodes.forEach(n=>n.style.width='133px');
        fitAll(root);
        const reused = nodes.every((n,i)=>n.textContent!==before || n.firstChild===first[i]);
        nodes.forEach(n=>n.style.width='3000px');
        fitAll(root);
        return [reused, nodes.every(n=>n.textContent===n.dataset.full)];
    """) == [True, True]


def test_bulk_fit_without_canvas(js):
    assert js("""
        const root = document.getElementById('root');
        fitContext = null;
        window.__setModels(Array.from({length:12}, (_,i)=>({
            name:'fallback-'+i+'-'+('原生测宽 test-').repeat(12), enabled:true
        })));
        const names = [...root.querySelectorAll('.model-name')];
        return names.length===12 && names.every(n=>n.textContent.endsWith('…') &&
            n.textContent.length>10 && n.scrollWidth<=n.clientWidth+1);
    """)
