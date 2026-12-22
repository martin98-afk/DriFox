"""个人信息：嵌入配置页的头像名片、授权和同步状态。"""

NAME = "personal"

STYLE = """
.pi {line-height:1.5;color:var(--text);min-width:0}
.pi [hidden] {display:none!important}
.pi-cover {position:relative;overflow:hidden;border-radius:var(--r-xl,18px);background:radial-gradient(ellipse at 85% 128%,#fe9665 0%,#be545c 23%,transparent 58%),linear-gradient(117deg,#161729,#35305a 68%,#765071);color:white;padding:26px 24px;min-height:154px;display:flex;align-items:center;gap:20px;isolation:isolate}
.pi-land,.pi-fx {position:absolute;inset:0;width:100%;height:100%;display:block;pointer-events:none;z-index:0}
/* 左侧文字压在星空上：暗角保证可读 */
.pi-cover:before {content:'';position:absolute;inset:0;background:linear-gradient(90deg,rgba(10,10,24,.62) 0%,rgba(10,10,24,.28) 42%,transparent 66%);pointer-events:none;z-index:1}
.pi-photo,.pi-id {position:relative;z-index:2}
.pi-photo {width:84px;height:84px;flex-shrink:0;border-radius:50%;border:3px solid #ffffffdc;background:#29263e;box-shadow:0 0 0 6px #ffffff17;overflow:hidden}
.pi-photo img,.pi-photo svg {width:100%;height:100%;object-fit:cover;display:block}
.pi-id {min-width:0;max-width:58%}
.pi-kicker {font:600 11px/1.6 Arial;letter-spacing:2.2px;color:#ffd2af}
.pi-name {font-size:1.65em;line-height:1.35;font-weight:700;margin:4px 0 7px;overflow-wrap:anywhere}
.pi-caption {font-size:.88em;color:#e3dfef}

/* 分区卡片：账户、指标、开关各自成块 */
.pi-card {border:1px solid var(--border);border-radius:var(--r-lg,14px);background:var(--panel);padding:16px 20px}
.pi-card + .pi-card {margin-top:12px}
/* 封面属于另一层级，间距必须大于卡间，否则粘连 */
.pi-cover + .pi-card {margin-top:16px}
.pi-head,.pi-line {display:flex;align-items:center;gap:14px}
.pi-head {gap:10px}
.pi-title {font-weight:600;font-size:1em;display:flex;align-items:center;gap:9px;flex:1;min-width:0}
.pi-title svg {width:21px;height:21px;flex-shrink:0;color:var(--accent)}
.pi-text {flex:1;min-width:0}
.pi-label {display:block;font-weight:600}
.pi-desc {font-size:.9em;color:var(--text-secondary);line-height:1.55;margin-top:2px;overflow-wrap:anywhere}
.pi-form {display:flex;align-items:center;gap:10px;flex:1;min-width:0}
.pi input {border:1px solid var(--border);border-radius:var(--r-sm,6px);min-width:0;flex:1;padding:8px 12px;font:inherit;background:var(--sunken);color:var(--text)}
.pi button {border-radius:var(--r-sm,6px);cursor:pointer;padding:8px 15px;border:1px solid var(--border);background:transparent;color:var(--text);font:inherit;white-space:nowrap;font-weight:500;transition:background .16s cubic-bezier(.33,1,.68,1),transform .16s cubic-bezier(.33,1,.68,1),color .16s cubic-bezier(.33,1,.68,1)}
.pi button:hover {background:var(--hover);transform:translateY(-1px)}
.pi button:disabled {cursor:default;opacity:.55;transform:none}
.pi button:focus-visible,.pi input:focus {outline:2px solid var(--accent);outline-offset:2px}
.pi .pi-main {display:flex;align-items:center;gap:7px;background:var(--accent);color:var(--switch-knob);border-color:transparent}
.pi .pi-main:hover {background:var(--accent);opacity:.9}
.pi .pi-main svg {width:16px;height:16px;flex-shrink:0}
.pi .pi-spin svg {animation:piSpin .9s linear infinite}
@keyframes piSpin {from{transform:rotate(0deg)}to{transform:rotate(360deg)}}
/* 危险操作降级为文字按钮，不和主操作抢视觉 */
.pi .pi-ghost {border-color:transparent;background:transparent;color:var(--text-secondary);padding:8px 10px}
.pi .pi-ghost:hover {background:transparent;color:var(--danger,#ff7b7b)}

/* 状态徽章：圆点表达状态（图形需 ≥3:1），文字走主题主色保证可读 */
.pi-badge {display:flex;align-items:center;gap:7px;padding:3px 11px 3px 9px;border-radius:var(--r-pill,999px);font-size:.82em;font-weight:600;background:var(--sunken);color:var(--text);white-space:nowrap;flex-shrink:0}
.pi-badge:before {content:'';width:7px;height:7px;border-radius:50%;background:var(--text-muted)}
.pi-badge[data-mode=idle] {background:rgba(14,159,110,.14)}
.pi-badge[data-mode=idle]:before {background:#0e9f6e}
.pi-badge[data-mode=error] {background:rgba(229,72,77,.13)}
.pi-badge[data-mode=error]:before {background:#e5484d}
.pi-badge[data-mode=syncing]:before {background:var(--accent);animation:piPulse 1.3s infinite alternate}

/* 已连接：账号身份条 + 右侧操作 */
.pi-account {display:flex;align-items:center;gap:13px;margin-top:12px;padding:12px 16px;border-radius:var(--r-md,10px);background:var(--sunken)}
.pi-mark {width:40px;height:40px;flex-shrink:0;display:flex;align-items:center;justify-content:center}
.pi-mark svg {width:26px;height:26px}
.pi-account-text {flex:1;min-width:0}
.pi-account-name {font-weight:600;font-size:1.02em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pi-account-sub {display:flex;align-items:center;gap:6px;margin-top:2px;font-size:.9em;color:var(--text-secondary);min-width:0}
.pi-account-sub svg {width:14px;height:14px;flex-shrink:0;color:var(--text-muted)}
.pi-account-sub span {overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pi-account-actions {display:flex;align-items:center;gap:6px;flex-shrink:0}

/* 指标块：把埋在灰字里的数字提到视觉层 */
.pi-stats {display:flex;gap:10px;margin-top:12px}
.pi-stat {flex:1;min-width:0;padding:12px;border-radius:var(--r-md,10px);border:1px solid var(--border);background:var(--surface)}
.pi-stat b {display:block;font-size:1.32em;line-height:1.25;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pi-stat span {display:block;margin-top:2px;font-size:.82em;color:var(--text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

.pi-note {margin-top:12px;font-size:.9em;color:var(--text-secondary);line-height:1.6;overflow-wrap:anywhere}
.pi-message {display:flex;align-items:flex-start;gap:8px;margin-top:12px;font-size:.92em;color:var(--text-secondary);overflow-wrap:anywhere;user-select:text}
.pi-message svg {width:16px;height:16px;flex-shrink:0;margin-top:3px;color:var(--text-muted)}
.pi-message[data-tone=error] svg {color:var(--danger)}
.pi-buttons {display:flex;flex-wrap:wrap;gap:10px;margin-top:12px}
.pi-buttons button {display:flex;align-items:center;gap:8px;justify-content:center;min-height:39px}
.pi-buttons button.pi-provider {flex:1;min-width:142px}
.pi-buttons svg {height:19px;width:19px;flex-shrink:0}

/* 开关 */
.pi .pi-toggle {padding:0;width:44px;min-width:44px;height:26px;border-radius:var(--r-pill,999px);background:var(--border);position:relative;flex-shrink:0}
.pi-toggle:before {content:'';position:absolute;left:3px;top:3px;width:20px;height:20px;background:var(--text-secondary);border-radius:50%;transition:transform .24s cubic-bezier(.34,1.4,.64,1)}
.pi .pi-toggle[aria-checked=true] {background:var(--accent);border-color:transparent}
.pi-toggle[aria-checked=true]:before {transform:translateX(18px);background:var(--switch-knob)}

/* API Key 加密方式 */
.pi-secret-choices {display:flex;flex-wrap:wrap;gap:10px;margin-top:12px}
.pi .pi-choice {display:flex;flex:1 1 205px;min-width:0;white-space:normal;text-align:left;align-items:center;gap:11px;padding:12px;border-radius:var(--r-md,10px)}
.pi-choice svg {width:21px;height:21px;flex-shrink:0;color:var(--text-secondary)}
.pi-choice span {display:block;flex:1;min-width:0}
.pi-choice strong {display:block;font-weight:600;margin-bottom:3px}
.pi-choice em {display:block;font-style:normal;font-size:.9em;color:var(--text-secondary)}
.pi-choice::after {content:'';width:15px;height:15px;box-sizing:border-box;border-radius:50%;border:1px solid var(--text-muted);flex-shrink:0}
.pi .pi-choice[aria-pressed=true] {border-color:var(--accent);background:var(--hover)}
.pi-choice[aria-pressed=true] svg {color:var(--accent)}
.pi-choice[aria-pressed=true]::after {border:5px solid var(--accent);background:var(--switch-knob)}
.pi-secret-footer {display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px 12px;margin-top:12px}
.pi-secret-actions {display:flex;gap:8px;flex-wrap:wrap}
.pi .pi-secret-actions button {padding:5px 10px;font-size:.9em}
.pi .pi-secret-actions button[data-do=secretForget] {background:transparent;border-color:transparent;color:var(--text-secondary)}

.pi-scope {padding:14px 4px 4px;display:flex;gap:10px;align-items:flex-start}
.pi-scope svg {width:18px;height:18px;flex-shrink:0;color:var(--text-secondary);margin-top:2px}
@keyframes piPulse {from{opacity:.32}to{opacity:1}}
@media(max-width:520px){.pi .pi-choice {flex-basis:100%}.pi-stats {flex-wrap:wrap}.pi-stat {flex:1 1 calc(50% - 5px)}.pi-account {flex-wrap:wrap}.pi-account-actions {width:100%;justify-content:flex-end}}
@media(max-width:480px){.pi-cover{padding:20px 16px;gap:14px;min-height:124px}.pi-photo{width:62px;height:62px}.pi-name{font-size:1.35em}.pi-card{padding:14px 16px}.pi-form{flex-wrap:wrap}.pi-form input{width:100px;flex:1}.pi-cover:before{background:linear-gradient(90deg,rgba(10,10,24,.72) 0%,rgba(10,10,24,.5) 60%,rgba(10,10,24,.15) 100%)}.pi-id{max-width:69%}.pi button{padding:8px 10px}.pi-line{flex-wrap:wrap}}
@media(prefers-reduced-motion:reduce){.pi *{animation:none!important;transition:none!important}}
"""

SCRIPT = """
let piSkyToken = 0;
registerPage('personal', function(row) {
    const box = el('div','pi');
    // 仅静态绘图和结构使用模板。账号、昵称、错误信息始终用 textContent。
    box.innerHTML = `
    <div class="pi-cover">
      <svg class="pi-land" viewBox="0 0 720 200" preserveAspectRatio="xMaxYMax slice" aria-hidden="true">
        <defs>
          <linearGradient id="piSky" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#0f1226"/><stop offset=".55" stop-color="#2a2850"/><stop offset="1" stop-color="#6a4769"/></linearGradient>
          <radialGradient id="piSun" cx=".5" cy=".35" r=".7"><stop offset="0" stop-color="#fff3bd"/><stop offset=".55" stop-color="#ffd08a"/><stop offset="1" stop-color="#f09a69"/></radialGradient>
        </defs>
        <rect width="720" height="200" fill="url(#piSky)"/>
        <circle cx="592" cy="88" r="38" fill="url(#piSun)"/>
        <path d="M554 88a38 38 0 0 1 76 0Z" fill="#ffe7b7" opacity=".45"/>
        <path d="M290 200L410 108L478 142L548 94L632 136L720 78L720 200Z" fill="#7a4d72"/>
        <path d="M310 200L428 150L498 174L578 120L662 154L720 126L720 200Z" fill="#46345e"/>
        <path d="M330 200L462 176L546 188L650 150L720 176L720 200Z" fill="#221f3c"/>
      </svg>
      <svg class="pi-fx" viewBox="0 0 720 200" preserveAspectRatio="xMaxYMax slice" aria-hidden="true">
        <defs>
          <radialGradient id="piGl" cx=".5" cy=".5" r=".5"><stop offset="0" stop-color="#ffd9a0" stop-opacity=".5"/><stop offset="1" stop-color="#ffd9a0" stop-opacity="0"/></radialGradient>
        </defs>
        <circle data-glow cx="592" cy="88" r="82" fill="url(#piGl)"/>
        <g fill="#fff4df">
          <circle data-tw data-ph="0.4" cx="72" cy="40" r="1.3" opacity=".65"/>
          <circle data-tw data-ph="1.8" cx="142" cy="22" r="1.1" opacity=".5"/>
          <circle data-tw data-ph="3.0" cx="212" cy="62" r="1.5" opacity=".7"/>
          <circle data-tw data-ph="0.8" cx="286" cy="30" r="1.2" opacity=".55"/>
          <circle data-tw data-ph="2.2" cx="344" cy="74" r="1.1" opacity=".5"/>
          <circle data-tw data-ph="1.3" cx="410" cy="30" r="1.4" opacity=".65"/>
          <circle data-tw data-ph="3.5" cx="486" cy="56" r="1.2" opacity=".55"/>
          <circle data-tw data-ph="0.6" cx="536" cy="24" r="1.4" opacity=".65"/>
          <circle data-tw data-ph="2.9" cx="656" cy="54" r="1.2" opacity=".55"/>
        </g>
        <g data-dust></g>
        <line data-met="0" x1="0" y1="0" x2="84" y2="-33" stroke="#ffe9c4" stroke-width="2" stroke-linecap="round" transform="translate(-300 -300)"/>
        <line data-met="1" x1="0" y1="0" x2="60" y2="-23" stroke="#ffd8b0" stroke-width="1.4" stroke-linecap="round" transform="translate(-300 -300)"/>
      </svg>
      <div class="pi-photo"><svg viewBox="0 0 80 80" aria-hidden="true"><circle cx="40" cy="40" r="40" fill="#44365f"/><path fill="#ff9851" d="M9 13l22 11h18l22-11-5 35-26 21L14 48Z"/><path fill="#ffe2b7" d="M14 48l11-7 12 10 3 9 3-9 12-10 11 7-26 21Z"/><path fill="#28223b" d="M21 35l12 6 2 6-9-3ZM59 35l-12 6-2 6 9-3ZM34 55h12l-6 7Z"/></svg><img hidden alt="账户头像"></div>
      <div class="pi-id"><div class="pi-kicker">DRIFOX</div><div class="pi-name"></div><div class="pi-caption"></div></div>
    </div>
    <div class="pi-card">
      <div class="pi-line">
        <div class="pi-text"><label class="pi-label" for="piNick">本机昵称</label><div class="pi-desc">独立于云账户，只用于本机显示。</div></div>
        <div class="pi-form"><input id="piNick" maxlength="40" aria-label="本机昵称"><button data-do="save">保存</button></div>
      </div>
    </div>
    <div class="pi-card">
      <div class="pi-head">
        <div class="pi-title"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 18a5 5 0 0 1-1-10 7 7 0 0 1 13.4 1 4.5 4.5 0 0 1 .1 9M12 21V11m-4 4 4-4 4 4"/></svg>账户云同步</div>
        <span class="pi-badge"></span>
      </div>
      <div class="pi-account">
        <span class="pi-mark" data-provider="Gitee"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="12" fill="#d93241"/><path d="M18 6H9q-3 0-3 3v6q0 3 3 3h6q3 0 3-3v-4h-7v2h5v2q0 1-1 1H9q-1 0-1-1V9q0-1 1-1h9Z" fill="white"/></svg></span>
        <span class="pi-mark" data-provider="GitHub"><svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 1a11 11 0 0 0-3.5 21.4v-2.8c-3 .6-3.6-1.3-3.6-1.3-.5-1.3-1.3-1.6-1.3-1.6-1-.7.1-.7.1-.7 1.1.1 1.7 1.2 1.7 1.2 1 1.7 2.7 1.2 3.3.9.1-.7.4-1.2.7-1.5-2.5-.3-5-1.2-5-5.5 0-1.2.4-2.2 1.1-3-.1-.3-.5-1.4.1-3 0 0 .9-.3 3.1 1.1a11 11 0 0 1 5.7 0c2.1-1.4 3.1-1.1 3.1-1.1.6 1.6.2 2.7.1 3 .7.8 1.1 1.8 1.1 3 0 4.3-2.5 5.2-5 5.5.4.4.8 1.1.8 2.2v3.6A11 11 0 0 0 12 1Z"/></svg></span>
        <div class="pi-account-text">
          <div class="pi-account-name"></div>
          <div class="pi-account-sub"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="4" y="10" width="16" height="11" rx="2"/><path d="M7 10V7a5 5 0 0 1 10 0v3"/></svg><span></span></div>
        </div>
        <div class="pi-account-actions">
          <button class="pi-main" data-do="sync"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg><span>立即同步</span></button>
          <button class="pi-ghost" data-do="disconnect">断开连接</button>
        </div>
      </div>
      <div class="pi-note" hidden></div>
      <div class="pi-buttons">
        <button class="pi-provider" data-do="gitee"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="12" fill="#d93241"/><path d="M18 6H9q-3 0-3 3v6q0 3 3 3h6q3 0 3-3v-4h-7v2h5v2q0 1-1 1H9q-1 0-1-1V9q0-1 1-1h9Z" fill="white"/></svg>使用 Gitee 登录</button>
        <button class="pi-provider" data-do="github"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 1a11 11 0 0 0-3.5 21.4v-2.8c-3 .6-3.6-1.3-3.6-1.3-.5-1.3-1.3-1.6-1.3-1.6-1-.7.1-.7.1-.7 1.1.1 1.7 1.2 1.7 1.2 1 1.7 2.7 1.2 3.3.9.1-.7.4-1.2.7-1.5-2.5-.3-5-1.2-5-5.5 0-1.2.4-2.2 1.1-3-.1-.3-.5-1.4.1-3 0 0 .9-.3 3.1 1.1a11 11 0 0 1 5.7 0c2.1-1.4 3.1-1.1 3.1-1.1.6 1.6.2 2.7.1 3 .7.8 1.1 1.8 1.1 3 0 4.3-2.5 5.2-5 5.5.4.4.8 1.1.8 2.2v3.6A11 11 0 0 0 12 1Z"/></svg>使用 GitHub 登录</button>
        <button data-do="sync"><span>立即同步</span></button><button data-do="cancel">取消登录</button>
      </div>
      <div class="pi-stats" hidden>
        <div class="pi-stat"><b class="pi-stat-providers"></b><span>可同步供应商</span></div>
        <div class="pi-stat"><b class="pi-stat-time"></b><span>最近同步</span></div>
        <div class="pi-stat"><b class="pi-stat-keys"></b><span>本机 API Key</span></div>
      </div>
      <div class="pi-message" role="status" aria-live="polite">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8v.5"/></svg>
        <span></span>
      </div>
    </div>
    <div class="pi-card">
      <div class="pi-line">
        <div class="pi-text"><div class="pi-label">自动同步</div><div class="pi-desc pi-auto-desc"></div></div>
        <button class="pi-toggle pi-auto-toggle" role="switch" aria-label="自动同步"></button>
      </div>
    </div>
    <div class="pi-card">
      <div class="pi-line">
        <div class="pi-text"><div class="pi-label">API Key 加密方式</div><div class="pi-desc pi-secret-status" role="status"></div></div>
        <button class="pi-toggle pi-secret-toggle" role="switch" aria-label="API Key 加密"></button>
      </div>
      <div class="pi-secret-choices" role="group" aria-label="选择加密方式">
        <button class="pi-choice" data-do="secretKeyring" data-mode="keyring">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true"><rect x="2" y="4" width="20" height="13" rx="2"/><path d="M12 17v3m-4 0h8m-12-7h16"/></svg>
          <span><strong>系统钥匙串</strong><em>本机钥匙串保存，私有云仓库同步明文</em></span>
        </button>
        <button class="pi-choice" data-do="secretPasswordMode" data-mode="password">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true"><rect x="4" y="10" width="16" height="11" rx="2"/><path d="M7 10V7a5 5 0 0 1 10 0v3m-5 5v2"/></svg>
          <span><strong>密码加密</strong><em>私有云仓库保存密文，换机用同一密码解锁</em></span>
        </button>
      </div>
      <div class="pi-secret-footer" hidden><span class="pi-desc">换机时用同一密码即可解出已同步的密钥。</span>
        <div class="pi-secret-actions"><button data-do="secretPassword">设置密码</button><button data-do="secretForget">清除记住的密码</button></div>
      </div>
    </div>
    <div class="pi-scope"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M12 2l9 4v6q-1 7-9 10-8-3-9-10V6ZM8 12l3 3 5-6"/></svg><span class="pi-desc">同步完整供应商配置、全部 API Key、模型参数和常用偏好，单份上限 128 KiB。钥匙串和不加密模式上传明文，密码模式上传密文。OAuth 账号需在新设备上重新授权。</span></div>`;
    const find = selector => box.querySelector(selector);
    const input = find('#piNick'), toggle = find('.pi-auto-toggle'), secretToggle = find('.pi-secret-toggle');
    const buttons = find('.pi-buttons');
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
        // 已连接：账号条承载身份与操作；未连接：说明 + 登录入口
        const account = find('.pi-account'), note = find('.pi-note');
        account.hidden = !p.connected;
        note.hidden = p.connected;
        note.textContent = available ?
            '在浏览器完成授权。首次同步以个人私有仓库中已有偏好为准。' :
            '当前版本尚未启用浏览器授权。你仍可管理本机设置。';
        find('.pi-account-name').textContent = '@' + (p.login || '');
        find('.pi-account-sub span').textContent = p.provider + '  ·  私有仓库 DriFox_settings';
        for (const mark of box.querySelectorAll('.pi-mark')) mark.hidden = mark.dataset.provider !== p.provider;
        find('.pi-stats').hidden = !p.connected;
        find('.pi-stat-providers').textContent = String(p.providerCount);
        find('.pi-stat-time').textContent = p.lastSync || '—';
        find('.pi-stat-keys').textContent = String(p.encryption.keyCount);
        const message = find('.pi-message');
        message.lastElementChild.textContent = busy ? '正在同步用户配置…' : p.message;
        message.hidden = !message.lastElementChild.textContent;
        message.dataset.tone = p.status === 'error' ? 'error' : 'info';
        for (const name of ['Gitee','GitHub']) {
            const btn = action(name.toLowerCase());
            btn.hidden = p.authorizing || p.connected;
            btn.disabled = !p.logins[name];
            if (!p.logins[name]) btn.lastChild.textContent = name + ' 暂不可用';
        }
        // 立即同步有两个落点：已连接在账号条内，未连接在按钮行
        for (const btn of box.querySelectorAll('[data-do="sync"]')) {
            btn.disabled = busy || p.authorizing || (!p.connected && !available);
            btn.classList.toggle('pi-spin', busy);
            btn.lastElementChild.textContent = busy ? '同步中…' : '立即同步';
        }
        action('disconnect').disabled = busy;
        action('cancel').hidden = !p.authorizing;
        action('cancel').disabled = p.cancelling;
        buttons.hidden = p.connected || !Array.from(buttons.children).some(button => !button.hidden);
        toggle.setAttribute('aria-checked', String(p.auto));
        const enc = p.encryption;
        secretToggle.setAttribute('aria-checked', String(enc.mode !== 'none'));
        find('.pi-secret-status').textContent = enc.status;
        for (const button of box.querySelectorAll('.pi-choice')) {
            button.setAttribute('aria-pressed', String(button.dataset.mode === enc.mode));
        }
        find('.pi-secret-footer').hidden = !enc.locked && enc.mode !== 'password';
        action('secretPassword').textContent = enc.locked ? '输入密码解锁' : enc.hasPassword ? '修改密码' : '设置密码';
        action('secretForget').hidden = enc.locked || !enc.hasPassword;
        find('.pi-auto-desc').textContent = p.auto ? '每小时检查一次，有变化才提交。' : '首次绑定后，仅在点击「立即同步」时同步。';
        reportHeight();
    };
    window.updatePersonal(state.values[row.key]);
    // 封面动态背景：星尘漂移 + 流星 + 星芒闪烁 + 日晕呼吸（rAF 改 SVG 属性）
    // 动态元素全部放在独立层 .pi-fx，静态天空/太阳/山留在 .pi-land 不再被改属性，
    // 这样每帧重栅格只落在小尺寸动态层，代价可控；仍节流到 ~15fps
    const sky = find('.pi-fx');
    const token = ++piSkyToken;
    if (sky) {
        const NS = 'http://www.w3.org/2000/svg';
        const dustLayer = sky.querySelector('[data-dust]');
        const particles = [];
        const dustColors = ['#ffe8c2', '#d5c8ff', '#9fe0ff', '#ffc9ad'];
        for (let i = 0; i < 20; i++) {
            const dot = document.createElementNS(NS, 'circle');
            const p = { x: Math.random() * 720, y: Math.random() * 200,
                vx: 5 + Math.random() * 12, vy: -(2 + Math.random() * 7),
                ph: Math.random() * 6.28, amp: 3 + Math.random() * 8, el: dot };
            dot.setAttribute('cx', p.x.toFixed(1));
            dot.setAttribute('cy', p.y.toFixed(1));
            dot.setAttribute('r', (0.8 + Math.random() * 1.9).toFixed(2));
            dot.setAttribute('fill', dustColors[i % dustColors.length]);
            dot.setAttribute('opacity', (0.3 + Math.random() * 0.55).toFixed(2));
            dustLayer.appendChild(dot);
            particles.push(p);
        }
        const twinkles = Array.from(sky.querySelectorAll('[data-tw]')).map(el => ({
            el, base: parseFloat(el.getAttribute('r')) || 1.5, ph: parseFloat(el.getAttribute('data-ph')) || 0,
        }));
        const glow = sky.querySelector('[data-glow]');
        const glowBase = glow ? (parseFloat(glow.getAttribute('r')) || 0) : 0;
        // 流星起点限制在右上天区：终点是起点再往左下 168/66，不侵入左侧文字区
        const rollMeteorStart = () => [600 + Math.random() * 118, -4 + Math.random() * 46];
        const meteors = Array.from(sky.querySelectorAll('[data-met]')).map((el, i) => ({
            el,
            start: rollMeteorStart(),
            prev: 0,
            period: i === 0 ? 12.6 : 17.4,
            offset: i === 0 ? 0 : 6.2,
        }));
        const METEOR_FLIGHT = 1.45;
        const FRAME_MS = 66;
        let last = Date.now(), painted = 0, t = 0;
        const frame = () => {
            if (token !== piSkyToken || document.querySelector('.pi-fx') !== sky) return;
            requestAnimationFrame(frame);
            const now = Date.now();
            if (now - painted < FRAME_MS) return;
            const dt = Math.min(0.2, (now - last) / 1000);
            last = now;
            painted = now;
            t += dt;
            for (const p of particles) {
                p.x += p.vx * dt; p.y += p.vy * dt;
                if (p.x > 730) p.x = -10;
                if (p.y < -10) p.y = 210;
                p.el.setAttribute('cx', (p.x + Math.sin(t * 1.1 + p.ph) * p.amp).toFixed(1));
                p.el.setAttribute('cy', p.y.toFixed(1));
            }
            for (let i = 0; i < twinkles.length; i++) {
                const s = twinkles[i];
                s.el.setAttribute('r', (s.base * (0.55 + 0.45 * (0.5 + 0.5 * Math.sin(t * 1.7 + s.ph)))).toFixed(2));
            }
            for (const m of meteors) {
                const local = (t + m.offset) % m.period;
                if (local < m.prev) m.start = rollMeteorStart();
                m.prev = local;
                if (local < METEOR_FLIGHT) {
                    const pr = local / METEOR_FLIGHT;
                    m.el.setAttribute('transform',
                        'translate(' + (m.start[0] - 168 * pr).toFixed(1) + ' ' + (m.start[1] + 66 * pr).toFixed(1) + ')');
                    m.el.setAttribute('opacity', Math.pow(Math.sin(Math.PI * pr), 1.5).toFixed(2));
                } else if (m.el.getAttribute('opacity') !== '0') {
                    m.el.setAttribute('transform', 'translate(-300 -300)');
                    m.el.setAttribute('opacity', '0');
                }
            }
            if (glow) glow.setAttribute('r', (glowBase * (1 + 0.05 * Math.sin(t * 1.5))).toFixed(1));
        };
        requestAnimationFrame(frame);
    }
    return box;
});
"""
