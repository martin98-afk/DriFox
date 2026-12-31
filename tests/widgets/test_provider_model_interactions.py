"""供应商模型编辑的真实 Servo 交互，使用合成配置。"""

import json

import pytest

from plugins.qt_frontend.widgets.cards.settings.web_settings_page import _document
from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path


@pytest.fixture
def model_list(qtbot):
    if servo_host_path() is None:
        pytest.skip("需要 drifox-servo-host")
    items = [{"name": name, "enabled": True} for name in ("beta", "alpha", "gamma")]
    row = {"type": "models", "items": items, "key": "pe_models"}
    state = {"sections": [{"rows": [row]}], "values": {}}
    view = ServoView()
    qtbot.addWidget(view)
    view.resize(860, 520)
    view.show()
    script = "Object.assign(state, " + json.dumps(state) + "); render();"
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml(_document(state, extra_script=script, auto_connect=False))

    def js(code):
        response = []
        view.runJavaScript(code, response.append)
        qtbot.waitUntil(lambda: bool(response), timeout=5000)
        return response[0]

    qtbot.waitUntil(lambda: js("document.querySelectorAll('.model-row').length") == 3)
    js("""
        window.rows = () => [...document.querySelectorAll('.model-row')];
        window.names = () => rows().map(r => r.dataset.model).join(',');
        window.beta = rows()[0];
        window.toggle = document.querySelector('.models-toggle');
        window.search = document.querySelector('.models input');
    """)
    yield js
    view.close()


def test_switch_keeps_counts_sort_and_filter_in_sync(model_list):
    js = model_list
    js("beta.querySelector('.switch').click()")
    assert js("state.values['pe:model_on:beta']") is False
    assert js("beta.dataset.enabled") == "false"
    assert js("document.querySelector('.plugins-summary').textContent") == "共 3 个 · 停用 1 个"
    assert js("toggle.click(); names()") == "alpha,gamma"
    assert js("rows()[0].querySelector('.switch').click(); names()") == "gamma"
    assert js("toggle.click(); document.querySelector('.model-head-tail').click(); names()") == "beta,alpha,gamma"
    assert js("beta.querySelector('.switch').click(); names()") == "alpha,beta,gamma"
    assert js("document.querySelectorAll('.model-row[data-selected=true]').length") == 0


def test_reuse_rows_on_sort_and_search_but_replace_provider_data(model_list, qtbot):
    js = model_list
    js("beta.click(); document.querySelector('.model-head-name').click()")
    assert js("names()") == "alpha,beta,gamma"
    assert js("rows()[1] === beta && beta.dataset.selected === 'false'")
    js("search.value='eta'; search.dispatchEvent(new Event('input'))")
    qtbot.waitUntil(lambda: js("names()") == "beta")
    assert js("rows()[0] === beta && beta.querySelector('.model-name').getAttribute('data-query') === 'eta'")
    js("document.querySelector('.plugins-clear').click()")
    assert js("rows()[1] === beta && beta.querySelector('.model-name').textContent === 'beta'")
    js("window.__setModels([{name:'beta',enabled:false,meta:'256K'}])")
    assert js("rows().length === 1 && rows()[0] !== beta")
    assert js("rows()[0].querySelector('.model-meta').textContent") == "256K"
    assert js("rows()[0].querySelector('.switch').getAttribute('aria-checked')") == "false"


def test_match_highlight_preserves_fit_and_refreshes_when_hidden_theme_changes(model_list, qtbot):
    js = model_list
    js("""
        window.__setModels([{name:'alpha-'+'very-long-name-'.repeat(12),enabled:true},{name:'beta',enabled:true}]);
        window.label = rows()[0].querySelector('.model-name');
        window.shortName = label.textContent;
        window.setQuery = text => { search.value=text; search.dispatchEvent(new Event('input')) };
        setQuery('alp');
    """)
    qtbot.waitUntil(lambda: js("!!label.querySelector('mark')"))
    assert js("label.textContent === shortName && label.querySelector('mark').textContent === 'alp'")
    js("setQuery('beta')")
    qtbot.waitUntil(lambda: js("names()") == "beta")
    js("""
        window.__applyTheme(document.getElementById('theme').textContent + '#root .model-name{font-size:28px}', 'light');
        document.querySelector('.plugins-clear').click();
    """)
    assert js("label.isConnected && !label.querySelector('mark')")
    assert js("label.textContent.length") < js("shortName.length")
    assert js("label.scrollWidth <= label.clientWidth + 1")
    assert js("document.querySelector('.models .field-hint').style.display") == ""


def test_only_enabled_keeps_unaffected_rows_attached(model_list):
    js = model_list
    js("""
        rows()[1].querySelector('.switch').click();
        window.headCell = document.querySelector('.model-head-name');
        window.observer = new MutationObserver(() => {});
        observer.observe(beta.parentNode, {childList:true});
    """)
    assert js("""(() => {
        toggle.click();
        return observer.takeRecords().every(m => !Array.from(m.removedNodes).includes(beta));
    })()""")
    assert js("headCell.isConnected && names() === 'beta,gamma'")
    js("toggle.click();headCell.click()")
    assert js("headCell.isConnected && names() === 'alpha,beta,gamma'")
    js("headCell.click()")
    assert js("names() === 'gamma,beta,alpha' && headCell.dataset.order === 'desc'")
    js("window.__setModels([])")
    assert js("!headCell.isConnected && rows().length === 0")


def test_filter_keeps_matching_model_and_header_attached(model_list, qtbot):
    js = model_list
    js("""
        window.head = document.querySelector('.model-head');
        window.unmounted = [];
        window.watch = new MutationObserver(records => {
            for (const record of records) unmounted.push(...record.removedNodes);
        });
        watch.observe(head.parentElement, {childList:true});
        search.value = 'be';
        search.dispatchEvent(new Event('input'));
    """)
    qtbot.waitUntil(lambda: js("names()") == "beta")
    assert js("!unmounted.includes(beta) && !unmounted.includes(head)")
    js("document.querySelector('.plugins-clear').click()")
    assert js("names()") == "beta,alpha,gamma"
    assert js("!unmounted.includes(beta) && !unmounted.includes(head)")
    js("watch.disconnect(); head.querySelector('.model-head-name').click()")
    assert js("names()") == "alpha,beta,gamma"
    assert js("head.querySelector('.model-head-name').dataset.order") == "asc"
    js("head.querySelector('.model-head-name').click()")
    assert js("names()") == "gamma,beta,alpha"
    assert js("head.querySelector('.model-head-name').dataset.order") == "desc"


def test_sort_reuses_fitted_labels_without_forcing_layout(model_list):
    js = model_list
    js("""
        window.__setModels(Array.from({length: 24}, (_, i) => ({
            name: 'model-' + i + '-long-name'.repeat(14), enabled: true
        })));
        window.header = document.querySelector('.model-head-name');
        window.label = rows()[0].querySelector('.model-name');
        window.beforeText = label.textContent;
        window.beforeHeight = label.closest('.models-list').offsetHeight;
        header.focus();
    """)
    assert (
        js("""(() => {
        const fit = fitAll, report = reportHeight;
        let calls = 0;
        fitAll = (...args) => { calls++; return fit(...args); };
        reportHeight = () => { calls++; return report(); };
        try {
            header.click();
            header.click();
            return calls;
        } finally {
            fitAll = fit;
            reportHeight = report;
        }
    })()""")
        == 0
    )
    assert js("document.activeElement === header && header.dataset.order === 'desc'")
    assert js("label.isConnected && label.textContent === beforeText && label.scrollWidth <= label.clientWidth + 1")
    assert js("beforeHeight === label.closest('.models-list').offsetHeight")


def test_model_refresh_preserves_switch_and_updates_candidates(model_list):
    js = model_list
    js("""
        window.control = beta.querySelector('.switch');
        control.focus();
        window.applyList = (enabled, candidates) => __setModels(
            [{name: 'beta', enabled}, {name: 'alpha', enabled: true}],
            candidates.map(name => ({name, reason:'可恢复'}))
        );
        applyList(false, ['gamma', 'omega']);
        window.candidateHead = document.querySelector('.models-cand-head');
        window.chips = () => [...document.querySelectorAll('.models-cand-chip')];
    """)
    assert js("document.activeElement === control && rows()[0] === beta && names() === 'beta,alpha'")
    assert js("control.getAttribute('aria-checked') === 'false' && beta.dataset.enabled === 'false'")
    assert js("candidateHead.textContent.includes('2') && !chips().length")
    js("candidateHead.click(); window.omega = chips()[1]")
    assert js("omega.title === '可恢复' && omega.textContent === 'omega'")
    js("applyList(true, ['omega', 'gamma2'])")
    assert js("chips()[0] === omega && chips()[1].textContent === 'gamma2'")
    assert js("control.getAttribute('aria-checked') === 'true'")
    assert js("""
        (() => {
            const previous = bridge;
            let action;
            try {
                bridge = {invoke(value) { action = value; }};
                omega.click();
            } finally { bridge = previous; }
            return action;
        })()
    """) == "pe:model:restore:omega"
    js("candidateHead.click(); applyList(true, [])")
    assert js("candidateHead.getAttribute('aria-expanded') === 'false' && !chips().length")


def test_large_candidate_pages_filter_restore_and_refresh(model_list):
    js = model_list
    js("""
        window.choices = Array.from({length:4000}, (_,i) => ({name:'model-'+i, reason:'可恢复'}));
        window.headButton = document.querySelector('.models-cand-head');
        window.chips = () => [...document.querySelectorAll('.models-cand-chip')];
        __setModels([], choices);
        headButton.click();
    """)
    assert js("chips().length") == 48
    js("""
        window.pager = document.querySelector('.models-cand-nav');
        window.findChoice = pager.querySelector('input');
        window.buttons = pager.querySelectorAll('button');
        window.filterChoices = q => {
            findChoice.value = q;
            findChoice.dispatchEvent(new Event('input'));
        };
    """)
    assert js("buttons[0].disabled && !buttons[1].disabled")
    assert js("buttons[1].click(); chips()[0].textContent") == "model-48"
    assert js("filterChoices('MODEL-3999'); chips().length") == 1
    assert js("chips()[0].textContent") == "model-3999"
    assert js("buttons[0].disabled && buttons[1].disabled")
    assert (
        js("""(() => {
        const original = bridge;
        let action;
        try {
            bridge = {invoke(value) { action = value; }};
            findChoice.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter',cancelable:true}));
            if (document.activeElement !== chips()[0]) return 'focus';
            chips()[0].click();
        } finally { bridge = original; }
        return action;
    })()""")
        == "pe:model:restore:model-3999"
    )
    assert js("__setModels([], choices.slice(0,-1)); chips().length") == 0
    assert js("pager.textContent.includes('未找到')")
    assert js("""
        findChoice.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',cancelable:true}));
        findChoice.value === '' && chips().length === 48
    """)
    assert js("buttons[1].click(); __setModels([], choices.slice(0,49)); chips()[0].textContent") == "model-48"
    assert js("__setModels([], choices.slice(0,3)); pager.hidden && chips().length===3")
    assert js("headButton.click(); __setModels([], choices); pager.hidden && !chips().length")


def test_catalog_window_tracks_scroll_selection_and_filter(model_list, qtbot):
    js = model_list
    js("""
        window.models = Array.from({length:1200}, (_,i) => ({
            name:'model-' + String(i).padStart(4,'0'), enabled:i % 3 !== 0, meta:'128K'
        }));
        __setModels(models);
        window.listBox = document.querySelector('.models-list');
        window.startHeight = listBox.offsetHeight;
        window.checkedCount = () => document.querySelector('.models-batch-count').textContent;
    """)
    assert js("rows().length < 60 && rows()[0].dataset.model === 'model-0000'")
    js("rows()[2].click(); window.scrollTo(0, document.body.scrollHeight)")
    qtbot.waitUntil(lambda: js("rows().at(-1).dataset.model === 'model-1199'"))
    assert js("listBox.offsetHeight === startHeight && rows().length < 60")
    assert js("rows().at(-1).getBoundingClientRect().bottom <= innerHeight + 1")
    js("rows().at(-1).dispatchEvent(new MouseEvent('click',{bubbles:true,shiftKey:true}))")
    assert js("checkedCount()") == "已选 1198 项"
    js("window.scrollTo(0, 0)")
    qtbot.waitUntil(lambda: js("rows()[0].dataset.model === 'model-0000'"))
    assert js("rows()[2].dataset.selected === 'true' && rows()[0].dataset.selected === 'false'")
    js("document.querySelector('.model-head-check').click()")
    assert js("checkedCount()") == "已选 1200 项"
    js("search.value='1199'; search.dispatchEvent(new Event('input'))")
    qtbot.waitUntil(lambda: js("names()") == "model-1199")
    assert js("!checkedCount() && listBox.offsetHeight < 150 && !!rows()[0].querySelector('mark')")
    js("document.querySelector('.plugins-clear').click();toggle.click()")
    assert js("rows()[0].dataset.model==='model-0001' && rows().length < 60")
    js("document.querySelector('.model-head-check').click()")
    assert js("checkedCount()") == "已选 800 项"
    js("rows()[0].querySelector('.switch').click()")
    assert js("checkedCount()") == "已选 799 项"


def test_catalog_search_keys_do_not_toggle_models(model_list, qtbot):
    js = model_list
    js("""
        window.key = (target,key) => target.dispatchEvent(new KeyboardEvent(
            'keydown', {key, bubbles:true, cancelable:true}));
        search.focus();
        search.value = 'a';
        search.dispatchEvent(new Event('input'));
        key(search, 'ArrowDown');
    """)
    assert js("document.activeElement === rows()[0].querySelector('.model-check')")
    js("key(document.activeElement,'ArrowDown')")
    assert js("document.activeElement === rows()[1].querySelector('.model-check')")
    js("key(document.activeElement, 'Escape')")
    assert js("document.activeElement === search && search.value === 'a'")
    js("key(search,'Escape')")
    assert js("!search.value && !document.querySelector('.model-row[data-selected=true]')")
    assert js("!document.querySelector('.switch[aria-checked=false]')")


def test_model_state_update_skips_refit_but_respects_filter_and_sort(model_list):
    js = model_list
    js("""
        beta.click();
        window.control = beta.querySelector('.switch');
        control.focus();
        window.fitCount = 0;
        window.fit = fitAll;
        fitAll = (...args) => { ++fitCount; return fit(...args); };
        __setModels([{name:'beta',enabled:false},{name:'alpha',enabled:true},{name:'gamma',enabled:true}]);
        __setModelStates(['alpha'], false);
        fitAll = fit;
    """)
    assert js("fitCount") == 0
    assert js("document.activeElement === control && beta.dataset.selected === 'false'")
    assert js("document.querySelector('.models-batch-bar').hidden && beta.dataset.enabled === 'false'")
    assert js("document.querySelector('.plugins-summary').textContent.includes('停用 2 个')")
    assert js("toggle.click(); __setModelStates(['beta'], true); names()") == "beta,gamma"
    js("toggle.click(); document.querySelector('.model-head-tail').click()")
    assert js("names()") == "alpha,beta,gamma"
    assert js("__setModelStates(['gamma'], false); names()") == "alpha,gamma,beta"
