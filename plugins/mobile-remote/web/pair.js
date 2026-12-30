'use strict';
// 登录表单只保存设备凭证。固定安全码既不拼入 URL，也不进入草稿。
function setupPairing(api, onPaired) {
  const $ = id => document.getElementById(id);
  const field = $('pairCode'), button = $('pairBtn');
  const ua = navigator.userAgent;
  const defaultName = /iPhone/i.test(ua) ? 'iPhone' :
    /iPad/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1) ? 'iPad' :
    /Android/i.test(ua) ? 'Android 设备' : /Windows/i.test(ua) ? 'Windows 电脑' :
    /Macintosh/i.test(ua) ? 'Mac' : /Linux/i.test(ua) ? 'Linux 电脑' : '我的设备';
  $('pairName').placeholder = defaultName;
  const desktop = '电脑「设置 → 远程对话」';
  let mode = '', numeric = false, cooldown, request = 0;
  let invitation = new URLSearchParams(location.hash.slice(1)).get('pair');
  if (invitation !== null) history.replaceState(null, '', location.pathname + location.search);
  $('deviceLabel').textContent = defaultName;
  $('pairName').oninput = e => { $('deviceLabel').textContent = e.target.value.trim() || defaultName; };
  $('showCode').onclick = () => {
    const visible = field.type === 'password';
    field.type = visible ? 'text' : 'password';
    $('showCode').textContent = visible ? '隐藏' : '显示';
    $('showCode').setAttribute('aria-pressed', String(visible));
  };

  function update() {
    if (numeric) {
      const code = field.value.replace(/[０-９]/g, c => String(c.charCodeAt(0) - 0xff10)).replace(/[\s-]/g, '');
      if (code !== field.value) field.value = code;
      $('pairCount').textContent = /^\d{0,6}$/.test(code) ? code.length + ' / 6' : '需要 6 位数字';
    }
    field.removeAttribute('aria-invalid');
    if (!cooldown) $('pairMsg').textContent = '';
  }
  field.oninput = event => { if (!event.isComposing) update(); };
  field.oncompositionend = update;

  function wait(seconds) {
    const until = Date.now() + seconds * 1000;
    button.disabled = true;
    function tick() {
      const left = Math.ceil((until - Date.now()) / 1000);
      if (left > 0) { button.textContent = left + ' 秒后可重试'; return; }
      clearInterval(cooldown);
      cooldown = null;
      button.disabled = false;
      button.textContent = '连接 DriFox';
      $('pairMsg').textContent = '';
    }
    cooldown = setInterval(tick, 1000);
    tick();
  }

  async function submit() {
    if (!mode || button.disabled) return;
    update();
    if (!field.value || (numeric && !/^\d{6}$/.test(field.value))) {
      $('pairMsg').textContent = numeric ? '请输入完整的 6 位数字。' : '请输入安全码。';
      field.setAttribute('aria-invalid','true');
      field.focus();
      return;
    }
    button.disabled = field.readOnly = $('pairName').readOnly = true;
    button.textContent = '正在连接电脑…';
    try {
      const data = await api('/api/pair', {mode, code:field.value, device_name:$('pairName').value.trim() || defaultName});
      field.value = '';
      onPaired(data.token);
    } catch (err) {
      if (err.status === 409) { await show(err.message); return; }
      if (err.delay) {
        $('pairMsg').textContent = '尝试次数过多，稍后可继续连接。';
        wait(err.delay);
      } else {
        $('pairMsg').textContent = err.status === 403 && mode === 'once' ?
          '配对码无效或已过期，请在电脑上点「生成新二维码」。' : err.message;
        if (err.status === 403) { field.setAttribute('aria-invalid','true'); field.select(); }
      }
    } finally {
      field.readOnly = $('pairName').readOnly = false;
      if (!cooldown) { button.disabled = !mode; button.textContent = '连接 DriFox'; }
    }
  }

  async function show(message = '') {
    const current = ++request;
    clearInterval(cooldown);
    cooldown = null;
    mode = '';
    field.value = '';
    field.disabled = button.disabled = true;
    $('showCode').hidden = $('pairRetry').hidden = true;
    $('pairMsg').textContent = message;
    $('pairHint').textContent = '正在确认电脑的连接方式…';
    $('pairCount').textContent = '';
    try {
      const data = await api('/api/pairing');
      if (current !== request) return;
      const fixed = data.mode === 'fixed';
      if (!fixed && data.mode !== 'once') throw new Error('请先在电脑上重设安全码。');
      if (fixed && !window.isSecureContext) throw new Error('固定安全码需要 HTTPS。请用电脑上显示的 HTTPS 地址打开。');
      mode = data.mode;
      numeric = !fixed || data.pin_digits === 6;
      $('pairForm').dataset.mode = mode;
      $('pairHint').textContent = fixed ? '输入电脑上的安全码，配对后此设备会记住连接。' :
        '打开' + desktop + '，输入正在显示的 6 位数字。';
      $('pairLabel').textContent = fixed ? '固定安全码' : '一次性配对码';
      $('pairHelp').textContent = fixed ? '忘记安全码？' : '找不到配对码？';
      $('pairGuide').textContent = fixed ? '在' + desktop + '点「重设安全码」。重设后所有设备都要重新配对。' :
        '先在电脑启用服务。配对码 5 分钟内只能使用一次，过期后请点「生成新二维码」。';
      $('showCode').hidden = !fixed;
      $('showCode').setAttribute('aria-pressed','false');
      $('showCode').textContent = '显示';
      field.type = fixed ? 'password' : 'text';
      field.inputMode = numeric ? 'numeric' : 'text';
      field.autocomplete = fixed ? 'current-password' : 'one-time-code';
      field.maxLength = numeric ? 24 : 256;
      field.placeholder = numeric ? '000000' : '输入安全码';
      field.disabled = button.disabled = false;
      if (numeric) $('pairCount').textContent = '0 / 6';
      const code = invitation;
      invitation = null;
      if (!fixed && /^\d{6}$/.test(code || '')) { field.value = code; await submit(); }
    } catch (err) {
      if (current !== request) return;
      $('pairHint').textContent = '请确认电脑已唤醒，远程服务和访问地址仍然有效。';
      $('pairMsg').textContent = err.message;
      $('pairRetry').hidden = false;
    }
  }
  $('pairForm').onsubmit = e => { e.preventDefault(); submit(); };
  $('pairRetry').onclick = () => show();
  return {show, forgetInvitation() { invitation = null; }};
}
