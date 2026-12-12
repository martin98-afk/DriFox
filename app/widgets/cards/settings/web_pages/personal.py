"""个人信息：嵌入配置页的头像名片、授权和同步状态。"""

NAME = "personal"

STYLE = """
.pi {line-height:1.5;color:var(--text);min-width:0}
.pi [hidden] {display:none!important}
.pi-cover {position:relative;overflow:hidden;border-radius:17px;background:radial-gradient(ellipse at 85% 128%,#fe9665 0%,#be545c 23%,transparent 58%),linear-gradient(117deg,#161729,#35305a 68%,#765071);color:white;padding:26px 24px;min-height:154px;display:flex;align-items:center;gap:20px}
.pi-land {position:absolute;right:0;bottom:0;height:100%;width:47%;pointer-events:none}
.pi-photo,.pi-id {position:relative;z-index:1}
.pi-photo {width:84px;height:84px;flex-shrink:0;border-radius:50%;border:3px solid #ffffffdc;background:#29263e;box-shadow:0 0 0 6px #ffffff17;overflow:hidden}
.pi-photo img,.pi-photo svg {width:100%;height:100%;object-fit:cover;display:block}
.pi-id {min-width:0;max-width:58%}
.pi-kicker {font:600 11px/1.6 Arial;letter-spacing:2.2px;color:#ffd2af}
.pi-name {font-size:1.65em;line-height:1.35;font-weight:700;margin:4px 0 7px;overflow-wrap:anywhere}
.pi-caption {font-size:.88em;color:#e3dfef}
.pi-line,.pi-buttons,.pi-form {display:flex;align-items:center;gap:10px}
.pi-line {justify-content:space-between;padding:15px 0}
.pi-form {flex:1;min-width:0}
.pi input {border:1px solid var(--border);border-radius:9px;min-width:0;width:100%;padding:8px 12px;font:inherit;background:var(--sunken);color:var(--text)}
.pi button {border-radius:9px;cursor:pointer;padding:8px 15px;border:1px solid var(--border);background:var(--panel);color:var(--text);font:inherit;white-space:nowrap;font-weight:500;transition:background .15s,transform .15s}
.pi button:hover {background:var(--hover);transform:translateY(-1px)}
.pi button:disabled {cursor:default;opacity:.55;transform:none}
.pi button:focus-visible,.pi input:focus {outline:2px solid var(--accent);outline-offset:2px}
.pi .pi-main {background:var(--accent);color:var(--switch-knob);border-color:transparent}
.pi .pi-main:hover {background:var(--accent);opacity:.9}
.pi-card {border-radius:15px;border:1px solid var(--border);padding:0 19px;background:var(--sunken)}
.pi-title {font-weight:600;font-size:1.08em;display:flex;align-items:center;gap:9px}
.pi-title svg {width:22px;height:22px;color:var(--accent)}
.pi-badge {display:flex;align-items:center;gap:7px;font-size:.86em;color:var(--text-secondary);white-space:nowrap}
.pi-badge:before {content:'';width:7px;height:7px;border-radius:50%;background:var(--text-muted)}
.pi-badge[data-mode=idle]:before {background:#24bd8a}
.pi-badge[data-mode=error]:before {background:#ff715c}
.pi-badge[data-mode=syncing]:before {background:var(--accent);animation:piPulse 1.3s infinite alternate}
.pi-note,.pi-desc {font-size:.88em;color:var(--text-secondary);line-height:1.65;overflow-wrap:anywhere}
.pi-note {margin:0 0 14px}.pi-message {font-size:.94em;margin:10px 0;overflow-wrap:anywhere;user-select:text}
.pi-buttons {flex-wrap:wrap;margin-bottom:16px}
.pi-buttons button {display:flex;align-items:center;gap:8px;justify-content:center;min-height:39px}
.pi-buttons button.pi-provider {flex:1;min-width:142px}
.pi-buttons svg {height:19px;width:19px;flex-shrink:0}
.pi-auto {border-top:1px solid var(--border)}
.pi .pi-toggle {padding:0;width:41px;min-width:41px;height:23px;border-radius:16px;background:var(--border);position:relative}
.pi-toggle:before {content:'';position:absolute;left:4px;top:4px;width:13px;height:13px;background:var(--text-secondary);border-radius:50%;transition:transform .2s}
.pi .pi-toggle[aria-checked=true] {background:var(--accent);border-color:transparent}
.pi-toggle[aria-checked=true]:before {transform:translateX(18px);background:var(--switch-knob)}
.pi-count {font-size:.9em;color:var(--text-secondary);margin-bottom:12px}
.pi-encryption {border-top:1px solid var(--border);padding:16px 0 18px}
.pi-encryption-head,.pi-secret-footer {display:flex;align-items:center;justify-content:space-between;gap:12px}
.pi-secret-choices {display:flex;flex-wrap:wrap;gap:10px;margin-top:13px}
.pi .pi-choice {display:flex;flex:1 1 205px;min-width:0;white-space:normal;text-align:left;align-items:center;gap:11px;padding:13px;border-radius:11px}
.pi-choice svg {width:21px;height:21px;flex-shrink:0;color:var(--text-secondary)}
.pi-choice span {display:block;flex:1;min-width:0}
.pi-choice strong {display:block;font-weight:600;margin-bottom:3px}
.pi-choice::after {content:'';width:15px;height:15px;box-sizing:border-box;border-radius:50%;border:1px solid var(--text-muted);flex-shrink:0}
.pi .pi-choice[aria-pressed=true] {border-color:var(--accent);background:var(--hover)}
.pi-choice[aria-pressed=true] svg {color:var(--accent)}
.pi-choice[aria-pressed=true]::after {border:5px solid var(--accent);background:var(--switch-knob)}
.pi-secret-footer {flex-wrap:wrap;gap:6px 12px;margin-top:12px}
.pi-secret-status {flex:1 1 175px}
.pi-secret-actions {display:flex;gap:8px;flex-wrap:wrap}
.pi .pi-secret-actions button {padding:5px 10px;font-size:.9em}
.pi .pi-secret-actions button[data-do=secretForget] {background:transparent;border-color:transparent;color:var(--text-secondary)}
@media(max-width:520px){.pi .pi-choice {flex-basis:100%}}
.pi-scope {padding:15px 2px;display:flex;gap:10px;align-items:flex-start}
.pi-scope svg {width:18px;height:18px;flex-shrink:0;color:var(--text-secondary);margin-top:2px}
.pi-star {animation:piPulse 3.4s ease-in-out infinite alternate}
@keyframes piPulse {from{opacity:.32}to{opacity:1}}
@media(max-width:480px){.pi-cover{padding:19px 16px;gap:14px;min-height:124px}.pi-photo{width:62px;height:62px}.pi-name{font-size:1.35em}.pi-card{padding:0 13px}.pi-form{flex-wrap:wrap}.pi-form input{width:100px;flex:1}.pi-land{opacity:.55}.pi-id{max-width:69%}.pi button{padding:8px 10px}}
@media(prefers-reduced-motion:reduce){.pi *{animation:none!important;transition:none!important}}
"""

SCRIPT = """
registerPage('personal', function(row) {
    const box = el('div','pi');
    // 仅静态绘图和结构使用模板。账号、昵称、错误信息始终用 textContent。
    box.innerHTML = `
    <div class="pi-cover">
      <svg class="pi-land" viewBox="0 0 300 160" preserveAspectRatio="xMaxYMax slice" aria-hidden="true">
        <circle cx="222" cy="79" r="66" fill="none" stroke="#ffddbf" stroke-opacity=".24"/>
        <circle cx="222" cy="79" r="54" fill="none" stroke="#ffddbf" stroke-opacity=".36"/>
        <circle cx="222" cy="79" r="42" fill="#ffcf92"/>
        <path fill="#ffe5b0" d="M180 79a42 42 0 0 1 84 0Z"/>
        <path d="M20 160L136 75 167 106 196 86 225 114 276 63 314 92V160Z" fill="#92516d"/>
        <path d="M0 160L109 95 169 133 221 98 266 117 300 87V160Z" fill="#51385c"/>
        <path d="M0 160L97 132 155 146 251 112 300 135V160Z" fill="#27243f"/>
        <path fill="#ffc688" d="M193 130l6-13 1-10 7 5 8-6-1 12 6 5 11-7-4 11-11 4-8-5Z"/>
        <g fill="#fff5e1" class="pi-star"><path d="M123 24l2 7 7 2-7 2-2 7-2-7-7-2 7-2Z"/><circle cx="85" cy="58" r="2"/><circle cx="268" cy="21" r="1.7"/><circle cx="154" cy="53" r="1.6"/><circle cx="64" cy="26" r="1"/></g>
      </svg>
      <div class="pi-photo"><svg viewBox="0 0 80 80" aria-hidden="true"><circle cx="40" cy="40" r="40" fill="#44365f"/><path fill="#ff9851" d="M9 13l22 11h18l22-11-5 35-26 21L14 48Z"/><path fill="#ffe2b7" d="M14 48l11-7 12 10 3 9 3-9 12-10 11 7-26 21Z"/><path fill="#28223b" d="M21 35l12 6 2 6-9-3ZM59 35l-12 6-2 6 9-3ZM34 55h12l-6 7Z"/></svg><img hidden alt="账户头像"></div>
      <div class="pi-id"><div class="pi-kicker">DRIFOX</div><div class="pi-name"></div><div class="pi-caption"></div></div>
    </div>
    <div class="pi-line"><label for="piNick">本机昵称</label><div class="pi-form"><input id="piNick" maxlength="40" aria-label="本机昵称"><button data-do="save">保存</button></div></div>
    <div class="pi-card">
      <div class="pi-line"><div class="pi-title"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 18a5 5 0 0 1-1-10 7 7 0 0 1 13.4 1 4.5 4.5 0 0 1 .1 9M12 21V11m-4 4 4-4 4 4"/></svg>账户云同步</div><span class="pi-badge"></span></div>
      <div class="pi-count"></div><div class="pi-note"></div><div class="pi-message" role="status" aria-live="polite"></div>
      <div class="pi-buttons">
        <button class="pi-provider" data-do="gitee"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="12" fill="#d93241"/><path d="M18 6H9q-3 0-3 3v6q0 3 3 3h6q3 0 3-3v-4h-7v2h5v2q0 1-1 1H9q-1 0-1-1V9q0-1 1-1h9Z" fill="white"/></svg>使用 Gitee 登录</button>
        <button class="pi-provider" data-do="github"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 1a11 11 0 0 0-3.5 21.4v-2.8c-3 .6-3.6-1.3-3.6-1.3-.5-1.3-1.3-1.6-1.3-1.6-1-.7.1-.7.1-.7 1.1.1 1.7 1.2 1.7 1.2 1 1.7 2.7 1.2 3.3.9.1-.7.4-1.2.7-1.5-2.5-.3-5-1.2-5-5.5 0-1.2.4-2.2 1.1-3-.1-.3-.5-1.4.1-3 0 0 .9-.3 3.1 1.1a11 11 0 0 1 5.7 0c2.1-1.4 3.1-1.1 3.1-1.1.6 1.6.2 2.7.1 3 .7.8 1.1 1.8 1.1 3 0 4.3-2.5 5.2-5 5.5.4.4.8 1.1.8 2.2v3.6A11 11 0 0 0 12 1Z"/></svg>使用 GitHub 登录</button>
        <button class="pi-main" data-do="sync">立即同步</button><button data-do="disconnect">断开连接</button><button data-do="cancel">取消登录</button>
      </div>
      <div class="pi-line pi-auto"><div><strong>自动同步</strong><div class="pi-desc"></div></div><button class="pi-toggle" role="switch" aria-label="自动同步"></button></div>
      <section class="pi-encryption" aria-label="API Key 加密方式">
        <div class="pi-encryption-head"><strong>API Key 加密方式</strong>
          <button class="pi-toggle pi-secret-toggle" role="switch" aria-label="API Key 加密"></button>
        </div>
        <div class="pi-secret-choices" role="group" aria-label="选择加密方式">
          <button class="pi-choice" data-do="secretKeyring" data-mode="keyring">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true"><rect x="2" y="4" width="20" height="13" rx="2"/><path d="M12 17v3m-4 0h8m-12-7h16"/></svg>
            <span><strong>系统钥匙串</strong><span class="pi-desc">仅限本机，换机需重新填写</span></span>
          </button>
          <button class="pi-choice" data-do="secretPasswordMode" data-mode="password">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true"><rect x="4" y="10" width="16" height="11" rx="2"/><path d="M7 10V7a5 5 0 0 1 10 0v3m-5 5v2"/></svg>
            <span><strong>密码加密</strong><span class="pi-desc">加密同步，换机用密码恢复</span></span>
          </button>
        </div>
        <div class="pi-secret-footer"><span class="pi-desc pi-secret-status" role="status"></span>
          <div class="pi-secret-actions"><button data-do="secretPassword">设置密码</button><button data-do="secretForget">清除记住的密码</button></div>
        </div>
      </section>
    </div>
    <div class="pi-scope"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M12 2l9 4v6q-1 7-9 10-8-3-9-10V6ZM8 12l3 3 5-6"/></svg><span class="pi-desc">同步供应商地址、模型列表及常用偏好，单份上限 128 KiB。OAuth 账号需在新设备上重新授权。</span></div>`;
    const find = selector => box.querySelector(selector);
    const input = find('#piNick'), toggle = find('.pi-auto .pi-toggle'), secretToggle = find('.pi-secret-toggle');
    const action = key => find('[data-do="' + key + '"]');
    let draft = false;
    input.addEventListener('input', () => { draft = true; });
    input.addEventListener('keydown', e => {
        if (e.key === 'Enter' && !e.isComposing) action('save').click();
    });
    for (const button of box.querySelectorAll('[data-do]')) {
        button.addEventListener('click', () => {
            const key = button.dataset.do;
            if (key === 'save') {
                draft = false;
                bridge && bridge.setValue('nickname', input.value.trim());
            } else if (bridge) bridge.invoke(key);
        });
    }
    toggle.addEventListener('click', () => bridge && bridge.setValue('auto', toggle.getAttribute('aria-checked') === 'true' ? 'false' : 'true'));
    secretToggle.addEventListener('click', () => bridge && bridge.setValue('secretToggle', secretToggle.getAttribute('aria-checked') !== 'true' ? 'true' : 'false'));
    window.updatePersonal = function (p) {
        state.values.profile = p;
        const busy = p.connected && p.status === 'syncing';
        const name = p.nickname || p.login || 'DriFox 用户';
        find('.pi-name').textContent = name;
        find('.pi-caption').textContent = p.login ? p.provider + '  /  @' + p.login : '本机个人资料';
        if (!draft) input.value = p.nickname;
        const image = find('.pi-photo img');
        if (p.avatar && image.getAttribute('src') !== p.avatar) image.src = p.avatar;
        if (!p.avatar) image.removeAttribute('src');
        image.hidden = !p.avatar;
        find('.pi-photo svg').hidden = !!p.avatar;
        find('.pi-photo svg').style.display = p.avatar ? 'none' : 'block';
        const badge = find('.pi-badge');
        badge.dataset.mode = p.authorizing ? 'syncing' : p.connected ? p.status : 'off';
        badge.textContent = p.authorizing ? '授权中' : !p.connected ? '未连接' : ({idle:'已连接',syncing:'同步中',error:'同步失败'}[p.status] || '等待恢复');
        const available = p.logins.Gitee || p.logins.GitHub;
        find('.pi-note').textContent = p.connected ? '私有仓库  /  DriFox_settings' : available ?
            '在浏览器完成授权。首次同步以个人私有仓库中已有偏好为准。' :
            '当前版本尚未启用浏览器授权。你仍可管理本机设置。';
        const message = find('.pi-message');
        message.textContent = busy ? '正在同步用户配置…' : p.message;
        message.hidden = !message.textContent;
        for (const name of ['Gitee','GitHub']) {
            const btn = action(name.toLowerCase());
            btn.hidden = p.authorizing || p.connected;
            btn.disabled = !p.logins[name];
            if (!p.logins[name]) btn.lastChild.textContent = name + ' 暂不可用';
        }
        action('sync').disabled = busy || p.authorizing || (!p.connected && !available);
        action('sync').textContent = busy ? '同步中…' : '立即同步';
        action('disconnect').hidden = !p.connected;
        action('disconnect').disabled = busy;
        find('.pi-count').textContent = '可同步供应商  ·  ' + p.providerCount + ' 个';
        action('cancel').hidden = !p.authorizing;
        action('cancel').disabled = p.cancelling;
        toggle.setAttribute('aria-checked', String(p.auto));
        const enc = p.encryption;
        secretToggle.setAttribute('aria-checked', String(enc.mode !== 'none'));
        find('.pi-secret-status').textContent = enc.status;
        for (const button of box.querySelectorAll('.pi-choice')) {
            button.setAttribute('aria-pressed', String(button.dataset.mode === enc.mode));
        }
        find('.pi-secret-actions').hidden = enc.mode !== 'password';
        action('secretPassword').textContent = enc.locked ? '输入密码解锁' : enc.hasPassword ? '修改密码' : '设置密码';
        action('secretForget').hidden = enc.locked || !enc.hasPassword;
        find('.pi-auto .pi-desc').textContent = p.auto ? '每小时检查一次，有变化才提交。' : '仅在点击「立即同步」时同步。';
        reportHeight();
    };
    window.updatePersonal(state.values[row.key]);
    return box;
});
"""
