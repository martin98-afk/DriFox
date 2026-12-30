# -*- coding: utf-8 -*-
"""更新页顶部的产品介绍 / 版本横幅行（复用原有开关、单选、输入与动作通道）。"""

NAME = "update_hero"

STYLE = """
.update-hero {
    display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
    padding: 20px 20px; margin-bottom: 18px;
    background: var(--sunken); border: 1px solid transparent;
    border-radius: var(--r-md);
}
.update-hero:hover { background: var(--hover); border-color: var(--border); }
.update-hero-left { display: flex; flex-direction: column; gap: 5px; min-width: 0; flex: 1 1 160px; }
.update-hero-eyebrow { font-size: .82em; font-weight: 600; letter-spacing: .06em; color: var(--accent); }
.update-hero-title { font-size: 1.45em; font-weight: 700; color: var(--text); letter-spacing: -.01em; }
.update-hero-desc { font-size: .88em; color: var(--text-secondary); line-height: 1.5; }
.update-hero-meta { font-size: .8em; color: var(--text-muted); margin-top: 2px; }
.update-hero-actions { display: flex; align-items: center; gap: 8px; max-width: 100%; flex-wrap: wrap; }
.update-hero-actions .action.primary {
    background: var(--accent); border-color: var(--accent);
    color: var(--switch-knob); font-weight: 600;
}
#root .update-hero-actions .action.primary.search-target {
    background: var(--accent); outline-offset: 3px;
}
.update-hero-actions .action.primary:hover { opacity: .88; }
"""

SCRIPT = """
registerPage('update_hero', function (row) {
    const wrap = el('div', 'update-hero');
    const left = el('div', 'update-hero-left');
    left.appendChild(el('div', 'update-hero-eyebrow', row.eyebrow || 'SOFTWARE UPDATE'));
    left.appendChild(el('div', 'update-hero-title', row.title || 'DriFox'));
    if (row.desc) left.appendChild(el('div', 'update-hero-desc', row.desc));
    if (row.meta) left.appendChild(el('div', 'update-hero-meta', row.meta));
    wrap.appendChild(left);

    const actions = el('div', 'update-hero-actions');
    for (const act of row.actions || []) {
        const cls = 'action' + (act.small === false ? '' : ' small') + (act.primary ? ' primary' : '');
        const btn = el('button', cls, act.label);
        btn.type = 'button';
        btn.setAttribute('data-action', act.action || '');
        if (act.action) btn.dataset.setting = act.action;
        if (act.disabled) btn.disabled = true;
        btn.addEventListener('click', () => {
            if (btn.disabled) return;
            btn.disabled = true;
            bridge && bridge.invoke(act.action);
            setTimeout(() => { btn.disabled = false; }, 900);
        });
        actions.appendChild(btn);
    }
    wrap.appendChild(actions);
    return wrap;
});
"""
