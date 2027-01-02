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
.pi-namerow {display:flex;align-items:center;flex-wrap:wrap;gap:8px 10px;margin:4px 0 7px}
.pi-name {font-size:1.65em;line-height:1.35;font-weight:700;overflow-wrap:anywhere}
.pi-caption {font-size:.88em;color:#e3dfef}
.pi .pi-nick-edit {flex-shrink:0;box-sizing:border-box;width:30px;height:30px;padding:0;display:grid;place-items:center;border:1px solid #ffffff47;border-radius:8px;background:#ffffff1f;color:#fff;cursor:pointer}
.pi .pi-nick-edit:hover {background:#ffffff3d;transform:none}
.pi .pi-nick-edit:focus-visible {outline:2px solid #ffd2af;outline-offset:2px}
.pi .pi-nick-edit svg {width:16px;height:16px;color:#fff}
.pi-nickedit {min-width:0;max-width:100%;display:inline-flex;align-items:center;flex-wrap:wrap;gap:8px}
.pi-nick-input {font:inherit;font-size:1.65em;font-weight:700;line-height:1.35;color:#fff;background:#ffffff24;border:1px solid #ffffff80;border-radius:8px;padding:1px 10px;width:11em;min-width:0;max-width:100%}
.pi-nick-input:focus {outline:2px solid #ffd2af;outline-offset:1px}
.pi .pi-nick-save, .pi .pi-nick-cancel {border:0;border-radius:6px;padding:5px 12px;font-size:.8em;font-weight:600;white-space:nowrap}
.pi .pi-nick-save {background:#fff;color:#1a1730}
.pi .pi-nick-save:hover {background:#fff;opacity:.9;transform:none}
.pi .pi-nick-cancel {background:#ffffff29;color:#fff}
.pi .pi-nick-cancel:hover {background:#ffffff3d;transform:none}

/* 分区卡片：账户、指标、开关各自成块 */
.pi-card {border:1px solid var(--border);border-radius:12px;background:var(--panel);padding:16px 20px}
.pi-card + .pi-card {margin-top:12px}
/* 封面属于另一层级，间距必须大于卡间，否则粘连 */
.pi-cover + .pi-card {margin-top:16px}
.pi-head,.pi-line {display:flex;align-items:center;gap:14px}
.pi-head {gap:10px}
.pi-title {font-weight:600;font-size:1em;display:flex;align-items:center;gap:9px;flex:1;min-width:0}
.pi-title svg {width:21px;height:21px;flex-shrink:0;color:var(--accent)}
.pi-text {flex:1;min-width:0}
.pi-label {display:flex;align-items:center;gap:9px;font-weight:600}
.pi-label svg {width:21px;height:21px;flex-shrink:0;color:var(--accent)}
.pi-desc {font-size:.9em;color:var(--text-secondary);line-height:1.55;margin-top:2px;overflow-wrap:anywhere}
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

/* Token 用量：GitHub 贡献图式热力格 + 悬停明细 */
.pi-range {flex-shrink:0;font-size:.92em;color:var(--text-secondary)}
.pi .pi-retry {flex-shrink:0;font-size:.88em;padding:4px 10px}
.pi-heatwrap {position:relative;margin-top:12px}
.pi-heat {display:block;width:100%;height:auto;overflow:visible}
.pi-heat:empty {display:none}
.pi-heat-msg {padding:6px 0 4px;font-size:.9em;color:var(--text-secondary)}
.pi-foot {display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px 14px;margin-top:10px;font-size:.86em;color:var(--text-secondary)}
.pi-foot b {color:var(--text);font-weight:600;font-variant-numeric:tabular-nums}
.pi-legend {display:flex;align-items:center;gap:3px;font-size:.9em;color:var(--text-muted);white-space:nowrap}
.pi-legend span {margin:0 4px}
.pi-legend i {display:inline-block;width:11px;height:11px;border-radius:2px}
.pi-tip {position:absolute;z-index:6;transform:translate(-50%,-100%);min-width:136px;padding:8px 10px;border:1px solid var(--border);border-radius:10px;background:var(--panel);box-shadow:0 8px 24px rgba(0,0,0,.16);font-size:.82em;line-height:1.6;pointer-events:none}
.pi-tip[hidden] {display:none}
.pi-tip-date {font-weight:600;margin-bottom:2px;font-variant-numeric:tabular-nums}
.pi-tip-row {display:flex;align-items:center;gap:6px;color:var(--text-secondary);white-space:nowrap}
.pi-tip-row b {margin-left:auto;padding-left:16px;color:var(--text);font-weight:600;font-variant-numeric:tabular-nums}
.pi-tip-sum {margin-top:4px;padding-top:4px;border-top:1px solid var(--border);color:var(--text)}
.pi-dot {display:inline-block;width:8px;height:8px;border-radius:50%}
.pi-dot.in {background:#3b82f6}
.pi-dot.out {background:#8b5cf6}
.pi-tail {display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px 16px;margin-top:10px}
.pi-adv-bar {display:flex;justify-content:flex-end;flex:0 0 auto}
.pi .pi-adv-toggle {display:inline-flex;align-items:center;gap:6px;padding:5px 12px;font-size:.86em;font-weight:500;border:1px solid var(--border);border-radius:var(--r-sm,6px);background:transparent;color:var(--text)}
.pi .pi-adv-toggle:hover {background:var(--hover);transform:none}
.pi-adv-chev {width:7px;height:7px;border:solid var(--text-muted);border-width:0 1.6px 1.6px 0;transform:rotate(45deg);transition:transform .18s cubic-bezier(.33,1,.68,1);margin-bottom:2px}
.pi-adv-toggle[aria-expanded="true"] .pi-adv-chev {transform:rotate(-135deg)}
.pi-adv {display:grid;grid-template-columns:minmax(0,1.55fr) minmax(0,1fr);column-gap:20px;align-items:start}
.pi-sec {min-width:0;margin-top:12px;padding-top:10px;border-top:1px solid var(--border)}
.pi-sec-full {grid-column:1/-1}
.pi-sec-h {margin-bottom:6px;font-size:.82em;color:var(--text-secondary)}
.pi-sec-sub {margin:9px 0 4px;font-size:.82em;color:var(--text-secondary)}
.pi-stack {display:flex;height:10px;border-radius:5px;background:var(--sunken);overflow:hidden}
.pi-stack i {display:block;height:100%}
.pi-stack i.in {background:linear-gradient(90deg,#8dbbf8,#3b82f6)}
.pi-stack i.out {background:linear-gradient(90deg,#a78bfa,#8b5cf6)}
.pi-adv-legend {display:flex;flex-wrap:wrap;gap:4px 14px;margin-top:7px;font-size:.86em;color:var(--text-secondary)}
.pi-adv-legend b {color:var(--text);font-weight:600;font-variant-numeric:tabular-nums}
.pi-dot.cw {background:#ef9f27}
.pi-dot.miss {background:#b4b2a9}
.pi-model {display:grid;grid-template-columns:minmax(0,10.5em) 1fr auto;align-items:center;gap:10px;padding:2px 0;font-size:.86em}
.pi-model .nm {overflow-wrap:anywhere}
.pi-model .pct {color:var(--text-secondary);font-variant-numeric:tabular-nums;white-space:nowrap}
.pi-track {height:6px;border-radius:3px;background:var(--sunken);overflow:hidden}
.pi-track > i {display:block;height:100%;border-radius:3px;background:linear-gradient(90deg,#8dbbf8,#1c62d4)}
.pi-split {display:flex;height:100%}
.pi-split i {display:block;height:100%}
.pi-split i.in {background:linear-gradient(90deg,#8dbbf8,#3b82f6)}
.pi-split i.out {background:linear-gradient(90deg,#a78bfa,#8b5cf6)}
.pi-trendwrap {position:relative;margin-top:2px}
.pi-trend {display:flex;align-items:flex-end;gap:3px;height:52px}
.pi-trend i {display:block;flex:1;min-width:0;border-radius:2px 2px 0 0;background:linear-gradient(180deg,#8dbbf8,#1c62d4)}
.pi-trend i.z {height:2px;background:var(--sunken);border-radius:1px}
.pi-trend-axis {display:flex;justify-content:space-between;margin-top:4px;font-size:.78em;color:var(--text-muted);font-variant-numeric:tabular-nums}
.pi-cache-top {display:flex;align-items:baseline;gap:8px}
.pi-cache-pct {font-size:1.7em;font-weight:700;line-height:1.15;font-variant-numeric:tabular-nums}
.pi-cache-top span {font-size:.86em;color:var(--text-secondary)}
.pi-cache-rows {margin-top:8px;display:flex;flex-direction:column;gap:4px;font-size:.86em;color:var(--text-secondary)}
.pi-cache-row {display:flex;align-items:center;gap:6px}
.pi-cache-row b {margin-left:auto;color:var(--text);font-weight:600;font-variant-numeric:tabular-nums}
.pi-usage-note {flex:1 1 220px;min-width:0;font-size:.82em;color:var(--text-muted);line-height:1.55}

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
@media(max-width:520px){.pi .pi-choice {flex-basis:100%}.pi-stats {flex-wrap:wrap}.pi-stat {flex:1 1 calc(50% - 5px)}.pi-account {flex-wrap:wrap}.pi-account-actions {width:100%;justify-content:flex-end}.pi-adv {grid-template-columns:1fr}.pi-model {grid-template-columns:minmax(0,1fr) minmax(70px,1fr) auto}}
@media(max-width:480px){.pi-cover{padding:20px 16px;gap:14px;min-height:124px}.pi-photo{width:62px;height:62px}.pi-name{font-size:1.35em}.pi-card{padding:14px 16px}.pi-cover:before{background:linear-gradient(90deg,rgba(10,10,24,.72) 0%,rgba(10,10,24,.5) 60%,rgba(10,10,24,.15) 100%)}.pi-id{max-width:69%}.pi button{padding:8px 10px}.pi-line{flex-wrap:wrap}}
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
      <div class="pi-id"><div class="pi-kicker">DRIFOX</div><div class="pi-namerow" data-setting="personal_name" aria-live="polite"><span class="pi-name"></span><button class="pi-nick-edit" type="button" aria-label="编辑本机昵称" title="独立于云账户，只用于本机显示"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20h4l10-10-4-4L4 16Z"/><path d="M13.5 6.5l4 4"/></svg></button><span class="pi-nickedit" hidden><input class="pi-nick-input" maxlength="40" aria-label="本机昵称" placeholder="输入昵称"><button class="pi-nick-save" type="button">保存</button><button class="pi-nick-cancel" type="button">取消</button></span></div><div class="pi-caption"></div></div>
    </div>
    <div class="pi-card" data-setting="usage">
      <div class="pi-head">
        <div class="pi-title"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 20V11M9.5 20V4M15 20v-7M20.5 20V14"/></svg>Token 用量</div>
        <span class="pi-range">过去一年</span>
        <button type="button" class="pi-retry" data-do="retryUsage" hidden>重新统计</button>
      </div>
      <div class="pi-heatwrap">
        <svg class="pi-heat" role="img" aria-label="过去一年每日 token 用量热力图"></svg>
        <div class="pi-tip" hidden></div>
      </div>
      <div class="pi-heat-msg" role="status">正在统计本机用量…</div>
      <div class="pi-foot" hidden>
        <div>共 <b class="pi-foot-total">—</b> tokens · 日均 <b class="pi-foot-avg">—</b> · 活跃 <b class="pi-foot-active">—</b> 天</div>
        <div class="pi-legend" aria-label="颜色越深用量越多"><span>少</span><i></i><i></i><i></i><i></i><i></i><span>多</span></div>
      </div>
      <div class="pi-adv" hidden>
        <div class="pi-sec pi-sec-full">
          <div class="pi-sec-h">输入 / 输出构成</div>
          <div class="pi-stack" aria-hidden="true"><i class="in"></i><i class="out"></i></div>
          <div class="pi-adv-legend">
            <span><i class="pi-dot in"></i>输入 <b class="pi-adv-in"></b></span>
            <span><i class="pi-dot out"></i>输出 <b class="pi-adv-out"></b></span>
          </div>
          <div class="pi-sec-sub">按模型</div>
          <div class="pi-models"></div>
        </div>
        <div class="pi-sec">
          <div class="pi-sec-h">近 30 天趋势</div>
          <div class="pi-trendwrap">
            <div class="pi-trend" role="img" aria-label="近 30 天每日 token 用量"></div>
            <div class="pi-trend-axis"><span></span><span></span><span></span></div>
            <div class="pi-tip pi-trend-tip" hidden></div>
          </div>
        </div>
        <div class="pi-sec">
          <div class="pi-sec-h">缓存命中率</div>
          <div class="pi-cache-top"><b class="pi-cache-pct">—</b><span>过去一年</span></div>
          <div class="pi-cache-rows">
            <div class="pi-cache-row"><i class="pi-dot in"></i><span>缓存读取</span><b class="pi-cache-read">—</b></div>
            <div class="pi-cache-row"><i class="pi-dot cw"></i><span>缓存写入</span><b class="pi-cache-write">—</b></div>
            <div class="pi-cache-row"><i class="pi-dot miss"></i><span>未命中输入</span><b class="pi-cache-uncached">—</b></div>
            <div class="pi-cache-row pi-cache-missing" style="display:none" title="服务商未返回缓存读取量，这部分输入不计入命中率"><span>未上报缓存明细</span><b class="pi-cache-unknown">—</b></div>
          </div>
        </div>
      </div>
      <div class="pi-tail">
        <div class="pi-usage-note">数据来自本机会话历史，只在本机统计，不随云同步上传。</div>
        <div class="pi-adv-bar" hidden>
          <button class="pi-adv-toggle" type="button" aria-expanded="false"><span class="pi-adv-label">展开高级视图</span><span class="pi-adv-chev" aria-hidden="true"></span></button>
        </div>
      </div>
    </div>
    <div class="pi-card" data-setting="cloud_sync">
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
        <button data-do="cancel" hidden>取消登录</button>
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
    <div class="pi-card" data-setting="auto_sync">
      <div class="pi-line">
        <div class="pi-text"><div class="pi-label"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M12 7v5l4 2"/></svg>自动同步</div><div class="pi-desc pi-auto-desc"></div></div>
        <button class="pi-toggle pi-auto-toggle" role="switch" aria-label="自动同步"></button>
      </div>
    </div>
    <div class="pi-card" data-setting="secret_mode">
      <div class="pi-line">
        <div class="pi-text"><div class="pi-label"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6M15.5 7.5l2.3 2.3a1 1 0 0 0 1.4 0l2.1-2.1a1 1 0 0 0 0-1.4L19 4"/></svg>API Key 加密方式</div><div class="pi-desc pi-secret-status" role="status"></div></div>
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
    const toggle = find('.pi-auto-toggle'), secretToggle = find('.pi-secret-toggle');
    const buttons = find('.pi-buttons');
    const action = key => find('[data-do="' + key + '"]');
    let profile = state.values[row.key] || {};
    // 昵称就地编辑：封面名称右侧铅笔 → 输入框 + 保存/取消（Enter 保存、Esc 取消）
    const nameEl = find('.pi-name'), nickEditBtn = find('.pi-nick-edit'), nickEditBox = find('.pi-nickedit');
    const nickInput = find('.pi-nick-input'), nickSave = find('.pi-nick-save'), nickCancel = find('.pi-nick-cancel');
    let nickEditing = false;
    const setNickEditing = on => {
        nickEditing = on;
        nameEl.hidden = on;
        nickEditBtn.hidden = on;
        nickEditBox.hidden = !on;
        if (on) {
            nickInput.value = profile.nickname || '';
            nickInput.focus();
            nickInput.select();
        } else {
            nickEditBtn.focus();
        }
    };
    nickEditBtn.addEventListener('click', () => setNickEditing(true));
    nickCancel.addEventListener('click', () => setNickEditing(false));
    nickSave.addEventListener('click', () => {
        const value = nickInput.value.trim();
        setNickEditing(false);
        if (bridge) bridge.setValue('nickname', value);
    });
    nickInput.addEventListener('keydown', e => {
        if (e.isComposing) return;
        if (e.key === 'Enter') { e.preventDefault(); nickSave.click(); }
        else if (e.key === 'Escape') { e.preventDefault(); nickCancel.click(); }
    });
    for (const button of box.querySelectorAll('[data-do]')) {
        button.addEventListener('click', () => {
            if (bridge) bridge.invoke(button.dataset.do);
        });
    }
    toggle.addEventListener('click', () => bridge && bridge.setValue('auto', toggle.getAttribute('aria-checked') === 'true' ? 'false' : 'true'));
    secretToggle.addEventListener('click', () => bridge && bridge.setValue('secretToggle', secretToggle.getAttribute('aria-checked') !== 'true' ? 'true' : 'false'));

    // Token 用量：GitHub 贡献图式热力格（53 周 × 7 天，按日分 4 档蓝 + 空档）
    const heatSvg = find('.pi-heat'), heatMsg = find('.pi-heat-msg'), heatTip = find('.pi-heatwrap .pi-tip');
    const advBox = find('.pi-adv'), advBar = find('.pi-adv-bar'), advBtn = find('.pi-adv-toggle');
    const advLabel = find('.pi-adv-label');
    const advInBar = find('.pi-stack .in'), advOutBar = find('.pi-stack .out');
    const advInTxt = find('.pi-adv-in'), advOutTxt = find('.pi-adv-out');
    const modelsBox = find('.pi-models');
    const trendEl = find('.pi-trend'), trendAxis = find('.pi-trend-axis'), trendWrap = find('.pi-trendwrap');
    const trendTip = find('.pi-trend-tip');
    const cachePctEl = find('.pi-cache-pct'), cacheReadEl = find('.pi-cache-read');
    const cacheWriteEl = find('.pi-cache-write'), cacheUncachedEl = find('.pi-cache-uncached');
    const HEAT_NS = 'http://www.w3.org/2000/svg';
    const pad2 = n => (n < 10 ? '0' : '') + n;
    const fmtDayKey = d => d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
    const fmtMonthDay = d => pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
    // 转回数字只去掉小数末尾的零，保留 100K、120K 等整数的量级。
    const fmtTokens = n => n >= 1e9 ? Number((n / 1e9).toFixed(2)) + 'B'
        : n >= 1e6 ? Number((n / 1e6).toFixed(2)) + 'M'
        : n >= 1e3 ? Number((n / 1e3).toFixed(n >= 1e5 ? 0 : 1)) + 'K' : String(Math.round(n));
    let heatItems = [], heatCur = -1, usageRenderedKey = '';
    const heatPalette = () => document.documentElement.getAttribute('data-scheme') === 'dark'
        ? ['#22252b', '#0e3a6e', '#1a5aa8', '#2f80e0', '#69b3ff']
        : ['#ebedf0', '#c8e1ff', '#8dbbf8', '#4a90ee', '#1c62d4'];
    const heatRow = (cls, label, value, dotCls) => {
        const row = document.createElement('div');
        row.className = 'pi-tip-row' + (cls ? ' ' + cls : '');
        if (dotCls) {
            const dot = document.createElement('i');
            dot.className = 'pi-dot ' + dotCls;
            row.appendChild(dot);
        }
        const txt = document.createElement('span');
        txt.textContent = label;
        row.appendChild(txt);
        if (value != null) {
            const val = document.createElement('b');
            val.textContent = value;
            row.appendChild(val);
        }
        return row;
    };
    const heatWrap = find('.pi-heatwrap');
    const advOpen = () => advBtn.getAttribute('aria-expanded') === 'true';
    advBtn.addEventListener('click', () => {
        const open = !advOpen();
        advBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
        advLabel.textContent = open ? '收起高级视图' : '展开高级视图';
        advBox.hidden = !open;
        reportHeight();
    });
    const HEAT_COLS = 53, HEAT_STEP = 15, HEAT_CELL = 12, HEAT_TOP = 18;
    let heatViewW = 0, heatViewH = 0;
    const fillTip = (tip, it) => {
        tip.textContent = '';
        const head = document.createElement('div');
        head.className = 'pi-tip-date';
        head.textContent = fmtMonthDay(it.d);
        tip.appendChild(head);
        if (it.total > 0) {
            tip.appendChild(heatRow('', '输入', fmtTokens(it.input), 'in'));
            tip.appendChild(heatRow('', '输出', fmtTokens(it.output), 'out'));
            tip.appendChild(heatRow('pi-tip-sum', '合计', fmtTokens(it.total)));
        } else {
            tip.appendChild(heatRow('', '无用量', null));
        }
    };
    const showHeatTip = idx => {
        const it = heatItems[idx];
        if (!it || !heatViewW || !heatViewH) return;
        heatCur = idx;
        fillTip(heatTip, it);
        heatTip.hidden = false;
        const sr = heatSvg.getBoundingClientRect();
        const wr = heatWrap.getBoundingClientRect();
        const scaleX = sr.width / heatViewW, scaleY = sr.height / heatViewH;
        const col = Math.floor(idx / 7), row = idx % 7;
        const left = sr.left - wr.left + col * HEAT_STEP * scaleX;
        const top = sr.top - wr.top + (HEAT_TOP + row * HEAT_STEP) * scaleY;
        const cx = left + HEAT_CELL * scaleX / 2;
        const half = heatTip.offsetWidth / 2;
        heatTip.style.left = Math.min(Math.max(cx, half), Math.max(half, wr.width - half)) + 'px';
        if (top - heatTip.offsetHeight < 0) {
            heatTip.style.transform = 'translate(-50%, 0)';
            heatTip.style.top = (top + HEAT_CELL * scaleY + 6) + 'px';
        } else {
            heatTip.style.transform = 'translate(-50%, -100%)';
            heatTip.style.top = (top - 6) + 'px';
        }
    };
    const heatIndexAt = e => {
        if (!heatItems.length || !heatViewW || !heatViewH) return -1;
        const r = heatSvg.getBoundingClientRect();
        if (!r.width || !r.height) return -1;
        const sx = (e.clientX - r.left) / r.width * heatViewW;
        const sy = (e.clientY - r.top) / r.height * heatViewH;
        if (sx < 0 || sx > heatViewW || sy < HEAT_TOP) return -1;
        const col = Math.floor(sx / HEAT_STEP);
        const row = Math.floor((sy - HEAT_TOP) / HEAT_STEP);
        if (col < 0 || col >= HEAT_COLS || row < 0 || row >= 7) return -1;
        if (sx - col * HEAT_STEP > HEAT_CELL || sy - HEAT_TOP - row * HEAT_STEP > HEAT_CELL) return -1;
        const idx = col * 7 + row;
        return idx < heatItems.length ? idx : -1;
    };
    // 不依赖 SVG 子元素的 mouseover（Servo 下不稳），按坐标换算命中格子
    heatWrap.onmousemove = e => {
        const idx = heatIndexAt(e);
        if (idx < 0) {
            if (!heatTip.hidden) { heatTip.hidden = true; heatCur = -1; }
            return;
        }
        if (idx === heatCur) return;
        showHeatTip(idx);
    };
    heatWrap.onmouseleave = () => { heatTip.hidden = true; heatCur = -1; };
    // 近 30 天趋势：每日总量柱，悬停复用明细气泡
    let trendItems = [], trendCur = -1, trendMax = 0;
    const hideTrendTip = () => { trendTip.hidden = true; trendCur = -1; };
    const showTrendTip = idx => {
        const it = trendItems[idx];
        if (!it) return;
        trendCur = idx;
        fillTip(trendTip, it);
        trendTip.hidden = false;
        const r = trendEl.getBoundingClientRect(), wr = trendWrap.getBoundingClientRect();
        if (!r.width || !r.height) return;
        const cx = r.left - wr.left + (idx + 0.5) * r.width / trendItems.length;
        const half = trendTip.offsetWidth / 2;
        trendTip.style.left = Math.min(Math.max(cx, half), Math.max(half, wr.width - half)) + 'px';
        const frac = trendMax > 0 ? it.total / trendMax : 0;
        const barTop = r.top - wr.top + (1 - frac) * r.height;
        if (barTop - trendTip.offsetHeight < 0) {
            trendTip.style.transform = 'translate(-50%, 0)';
            trendTip.style.top = (barTop + 6) + 'px';
        } else {
            trendTip.style.transform = 'translate(-50%, -100%)';
            trendTip.style.top = (barTop - 4) + 'px';
        }
    };
    trendWrap.onmousemove = e => {
        if (!trendItems.length) return;
        const r = trendEl.getBoundingClientRect();
        if (!r.width || !r.height) return;
        if (e.clientY < r.top - 2 || e.clientY > r.bottom + 4 || e.clientX < r.left || e.clientX > r.right) {
            if (!trendTip.hidden) hideTrendTip();
            return;
        }
        const idx = Math.min(trendItems.length - 1, Math.max(0, Math.floor((e.clientX - r.left) / r.width * trendItems.length)));
        if (idx === trendCur) return;
        showTrendTip(idx);
    };
    trendWrap.onmouseleave = hideTrendTip;
    const renderUsage = u => {
        if (!u) {
            heatMsg.hidden = false;
            heatMsg.textContent = '正在统计本机用量…';
            return;
        }
        const key = JSON.stringify(u) + '|' + (document.documentElement.getAttribute('data-scheme') || 'light');
        const retry = action('retryUsage');
        retry.hidden = !u.stale;
        retry.disabled = !!profile.usageLoading;
        retry.textContent = profile.usageLoading ? '统计中…' : '重新统计';
        if (key === usageRenderedKey) return;
        usageRenderedKey = key;
        find('.pi-usage-note').textContent = u.stale
            ? '统计失败，保留上次的用量数据。'
            : '数据来自本机会话历史，只在本机统计，不随云同步上传。';
        const daysMap = u.days || {};
        const now = new Date();
        const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
        const cols = 53;
        const start = new Date(today.getFullYear(), today.getMonth(), today.getDate() - today.getDay() - (cols - 1) * 7);
        const items = [];
        for (let i = 0; i < cols * 7; i++) {
            const d = new Date(start.getFullYear(), start.getMonth(), start.getDate() + i);
            if (d > today) break;
            const pair = daysMap[fmtDayKey(d)] || [0, 0];
            const input = +pair[0] || 0;
            const output = +pair[1] || 0;
            items.push({ d, input, output, total: input + output });
        }
        heatItems = items;
        heatCur = -1;
        heatTip.hidden = true;
        heatSvg.textContent = '';
        const vals = items.map(it => it.total).filter(v => v > 0).sort((a, b) => a - b);
        if (!vals.length) {
            heatMsg.hidden = false;
            heatMsg.textContent = u.stale ? '暂时无法读取本机用量。' : '暂无 token 用量记录';
            find('.pi-usage-note').textContent = '数据来自本机会话历史，只在本机统计，不随云同步上传。';
            heatItems = [];
            heatViewW = 0;
            heatViewH = 0;
            find('.pi-foot').hidden = true;
            advBar.hidden = true;
            advBox.hidden = true;
            return;
        }
        heatMsg.hidden = true;
        const th = [0.2, 0.45, 0.7].map(p => vals[Math.floor(vals.length * p)] || 0);
        const level = v => {
            if (!v) return 0;
            for (let k = 0; k < th.length; k++) if (v <= th[k]) return k + 1;
            return 4;
        };
        const pal = heatPalette();
        const W = cols * HEAT_STEP - 3, H = HEAT_TOP + 7 * HEAT_STEP - 3;
        heatViewW = W;
        heatViewH = H;
        heatSvg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
        const seen = {};
        let lastEnd = -999;
        items.forEach((it, idx) => {
            const mkey = it.d.getFullYear() * 12 + it.d.getMonth();
            if (seen[mkey]) return;
            seen[mkey] = 1;
            const col = Math.floor(idx / 7);
            let x = col * HEAT_STEP;
            const text = (it.d.getMonth() + 1) + '月';
            const w = text.length * 10;
            if (x < lastEnd + 4) x = lastEnd + 4;
            let anchor = 'start';
            if (x + w > W) { x = W; anchor = 'end'; }
            const t = document.createElementNS(HEAT_NS, 'text');
            t.setAttribute('x', x);
            t.setAttribute('y', 11);
            t.setAttribute('font-size', '11');
            t.setAttribute('fill', '#8a94a6');
            t.setAttribute('text-anchor', anchor);
            t.textContent = text;
            heatSvg.appendChild(t);
            lastEnd = x + w;
        });
        items.forEach((it, idx) => {
            const col = Math.floor(idx / 7), row = idx % 7;
            const r = document.createElementNS(HEAT_NS, 'rect');
            r.setAttribute('x', col * HEAT_STEP);
            r.setAttribute('y', HEAT_TOP + row * HEAT_STEP);
            r.setAttribute('width', HEAT_CELL);
            r.setAttribute('height', HEAT_CELL);
            r.setAttribute('rx', 3);
            r.setAttribute('fill', pal[level(it.total)]);
            r.setAttribute('data-i', idx);
            heatSvg.appendChild(r);
        });
        let sum = 0, active = 0, sumIn = 0, sumOut = 0;
        items.forEach(it => { sum += it.total; if (it.total > 0) active++; sumIn += it.input; sumOut += it.output; });
        find('.pi-foot-total').textContent = fmtTokens(sum);
        find('.pi-foot-avg').textContent = fmtTokens(sum / items.length);
        find('.pi-foot-active').textContent = String(active);
        find('.pi-foot').hidden = false;
        box.querySelectorAll('.pi-legend i').forEach((el, i) => { el.style.background = pal[i]; });

        // 高级视图：输入/输出构成 + 按模型拆分 + 近 30 天趋势 + 缓存命中率
        const ioTotal = sumIn + sumOut;
        const inPct = ioTotal > 0 ? Math.round(sumIn / ioTotal * 100) : 0;
        advInBar.style.width = inPct + '%';
        advOutBar.style.width = (ioTotal > 0 ? 100 - inPct : 0) + '%';
        advInTxt.textContent = fmtTokens(sumIn) + ' · ' + inPct + '%';
        advOutTxt.textContent = fmtTokens(sumOut) + ' · ' + (ioTotal > 0 ? 100 - inPct : 0) + '%';

        modelsBox.textContent = '';
        const models = (u.models || []).filter(m => Array.isArray(m) && (+m[1] > 0));
        find('.pi-sec-sub').hidden = !models.length;
        modelsBox.hidden = !models.length;
        const modelTotal = models.reduce((s, m) => s + (+m[1] || 0), 0);
        for (const m of models) {
            const total = +m[1] || 0;
            const mIn = +m[2] || 0;
            const share = total > 0 ? Math.max(0, Math.min(100, mIn / total * 100)) : 0;
            const widthPct = modelTotal > 0 ? total / modelTotal * 100 : 0;
            const row = document.createElement('div');
            row.className = 'pi-model';
            const nm = document.createElement('span');
            nm.className = 'nm';
            nm.textContent = String(m[0]);
            const track = document.createElement('div');
            track.className = 'pi-track';
            const split = document.createElement('div');
            split.className = 'pi-split';
            split.style.width = widthPct + '%';
            const inSeg = document.createElement('i');
            inSeg.className = 'in';
            inSeg.style.width = share + '%';
            const outSeg = document.createElement('i');
            outSeg.className = 'out';
            outSeg.style.width = (100 - share) + '%';
            split.appendChild(inSeg);
            split.appendChild(outSeg);
            track.appendChild(split);
            const pctEl = document.createElement('span');
            pctEl.className = 'pct';
            pctEl.textContent = fmtTokens(total) + ' · ' + Math.round(widthPct) + '%';
            row.appendChild(nm);
            row.appendChild(track);
            row.appendChild(pctEl);
            modelsBox.appendChild(row);
        }

        trendItems = items.slice(-30);
        trendMax = trendItems.reduce((mx, it) => Math.max(mx, it.total), 0);
        trendCur = -1;
        trendTip.hidden = true;
        trendEl.textContent = '';
        trendItems.forEach(it => {
            const bar = document.createElement('i');
            if (it.total > 0 && trendMax > 0) bar.style.height = Math.max(4, Math.round(it.total / trendMax * 100)) + '%';
            else bar.className = 'z';
            trendEl.appendChild(bar);
        });
        if (trendItems.length) {
            const axis = trendAxis.children;
            axis[0].textContent = fmtMonthDay(trendItems[0].d);
            axis[1].textContent = fmtMonthDay(trendItems[Math.floor(trendItems.length / 2)].d);
            axis[2].textContent = fmtMonthDay(trendItems[trendItems.length - 1].d);
        }

        const cache = u.cache || {};
        const cRead = +cache.read || 0, cWrite = +cache.write || 0, cUnc = +cache.uncached || 0;
        const cTotal = cRead + cWrite + cUnc;
        cachePctEl.textContent = cTotal > 0 ? Math.round(cRead / cTotal * 100) + '%' : '—';
        cacheReadEl.textContent = fmtTokens(cRead);
        cacheWriteEl.textContent = fmtTokens(cWrite);
        cacheUncachedEl.textContent = fmtTokens(cUnc);
        const unknownEl = find('.pi-cache-unknown');
        unknownEl.textContent = fmtTokens(+cache.unknown || 0);
        find('.pi-cache-missing').style.display = +cache.unknown > 0 ? '' : 'none';

        advBar.hidden = false;
        advBox.hidden = !advOpen();
    };

    window.updatePersonal = function (p) {
        state.values.profile = p;
        const busy = p.connected && p.status === 'syncing';
        profile = p;
        const name = p.nickname || p.login || 'DriFox 用户';
        if (!nickEditing) nameEl.textContent = name;
        find('.pi-caption').textContent = p.login ? p.provider + '  /  @' + p.login : '本机个人资料';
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
        const keyNote = p.encryption.mode === 'password'
            ? 'API Key 使用密码加密后同步。'
            : '当前设置会将 API Key 以明文同步到私有仓库。可在下方改用密码加密。';
        note.textContent = available
            ? '登录后会立即同步，首次以私有仓库中的偏好为准。' + keyNote
            : '当前版本尚未启用浏览器授权。你仍可管理本机设置。';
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
            btn.hidden = p.authorizing || p.connected || !p.logins[name];
        }
        const sync = action('sync');
        sync.disabled = !p.connected || busy;
        sync.classList.toggle('pi-spin', busy);
        sync.lastElementChild.textContent = busy ? '同步中…' : '立即同步';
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
        find('.pi-auto-desc').textContent = p.auto
            ? (p.connected ? '每小时检查一次，有变化才提交。' : '登录后每小时检查一次，有变化才提交。')
            : '首次同步后，仅在点击「立即同步」时同步。';
        renderUsage(p.tokenUsage);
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
