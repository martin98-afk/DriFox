'use strict';
const $ = id => document.getElementById(id);
const TOKEN_KEY = 'mobile_remote_token';
let token = '';
try { token = localStorage.getItem(TOKEN_KEY) || ''; } catch { /* 隐私模式下仅保留在内存。 */ }
let chosen = '', windowId = '', sessionId = '', windows = [], messages = [];
let leftEdge = null;
let pendingKey = '', runId = '', busy = false, generation = 0, revision = 0;
let timer, stream, streamStartedAt = 0, lastPacket = 0, switching = false, online = false;
let resumeConnection = null;
let stateTag = '', statePath = '', reading = null, queued = false, failures = 0;
let messageVersion = '', refreshScheduled = false;
let displayFailed = false;
const actionsPending = new Set();
const sendingSessions = new Set();
const SESSION_KEY = 'mobile_remote_selection';
try { chosen = sessionStorage.getItem(SESSION_KEY) || ''; } catch {}
const NEW_DRAFT_ID = '*new-draft*';
const NEW_DRAFT_KEY = 'mobile_remote_new_draft';
let newDraft = null, draftSource = '';
try { newDraft = JSON.parse(sessionStorage.getItem(NEW_DRAFT_KEY) || 'null'); } catch {}
let desktopId = '', following = chosen === '*';
if (following) chosen = '';
if (newDraft) following = false;
const unread = new Set();
const positions = new Map();
// A short memory-only preview makes revisiting a session immediate. It never
// becomes authoritative and cannot send, approve, select files, or persist.
const conversationPreview = new Map();
let previewActive = false, previewScrollTop = 0;
function rememberReadingPosition() {
  if (!sessionId || sessionId === NEW_DRAFT_ID) return;
  const box=$('messages');
  positions.delete(sessionId);
  if (box.scrollHeight - box.clientHeight - box.scrollTop > 90) {
    if (positions.size>=4) positions.delete(positions.keys().next().value);
    positions.set(sessionId,{top:box.scrollTop,leftEdge,rows:leftEdge===null?[]:messages});
  }
}
function rememberPreview(id, title, rows) {
  if(!id) return;
  let remaining=96000;
  const recent=[];
  for(const m of rows.slice(-20).reverse()) {
    if(!['user','assistant'].includes(m.role) || typeof m.content!=='string') continue;
    if(m.content.length>remaining) break;
    remaining-=m.content.length;
    recent.unshift({index:m.index,role:m.role,content:m.content});
  }
  conversationPreview.delete(id);
  if(conversationPreview.size>=4) conversationPreview.delete(conversationPreview.keys().next().value);
  conversationPreview.set(id,{title,rows:recent});
}
function showSessionPreview(id) {
  const panel=$('sessionPreview');
  if(!panel?.replaceChildren) return;
  if(!previewActive) { rememberReadingPosition(); previewScrollTop=$("messages").scrollTop; }
  const cached=conversationPreview.get(id);
  panel.replaceChildren(node('div',cached?'缓存预览 · 正在同步':'正在读取会话…','preview-note'));
  if(cached) for(const m of cached.rows) {
    const row=messageRow(m);
    for(const el of row.querySelectorAll('a, button, input')) {
      el.tabIndex=-1;
      if (el.tagName==='BUTTON' || el.tagName==='INPUT') el.disabled=true;
    }
    panel.append(row);
  }
  panel.hidden=false;
  previewActive=true;
  $('messages').classList.add('previewing');
  $('currentTitle').textContent=cached?.title || '正在读取会话…';
  $('messages').scrollTop=$('messages').scrollHeight;
}
function hideSessionPreview() {
  if(!previewActive) return;
  previewActive=false;
  $('sessionPreview').hidden=true;
  $('sessionPreview').replaceChildren();
  $('messages').classList.remove('previewing');
  $('messages').scrollTop=previewScrollTop;
}
function revisionGuard() {
  revision++;
  reading?.controller.abort();
  reading = null;
}
function selectSession(id) {
  if (actionsPending.has('session')) return;
  $('toast').hidden = true;
  setNewDraft(null);
  following = !id;
  chosen = id;
  try { sessionStorage.setItem(SESSION_KEY, id || '*'); } catch {}
  switching = true;
  showSessionPreview(id);
  status('正在读取会话…', 'busy');
  controls();
  refresh();
}
const DRAFTS_KEY = 'mobile_remote_drafts';
let drafts = new Map();
const fileDrafts = new Map();
let pickerSession = '';
try { drafts = new Map(JSON.parse(sessionStorage.getItem(DRAFTS_KEY) || localStorage.getItem(DRAFTS_KEY) || '[]')); } catch { /* 当前标签内保留草稿。 */ }

function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (className) el.className = className;
  return el;
}
function notify(text) {
  const box = $('toast');
  box.textContent = text;
  box.hidden = false;
  clearTimeout(notify.timeout);
  notify.timeout = setTimeout(() => { box.hidden = true; }, 3500);
}
// 操作结果留在发起操作的会话选择面板。面板关掉后丢弃迟到的反馈。
function sheetStatus(message = '') {
  const box = $('sheetStatus');
  box.textContent = message;
  box.hidden = !message;
  if (message && $('sheet').open) box.scrollIntoView({block:'nearest'});
}
function status(text, kind) {
  $('dot').className = kind || '';
  $('activity').textContent = text;
  $('activity').title = text;
}
async function api(path, body, version = '', controller = new AbortController()) {
  const issuedTo = token;
  const headers = { Authorization: 'Bearer ' + token };
  const isState = path.startsWith('/api/state');
  const conditional = isState || path === '/api/sidebar';
  if (conditional) headers['X-DriFox-State'] = version || 'initial';
  const opts = { headers, cache: 'no-store' };
  if (body !== undefined) {
    opts.method = 'POST';
    opts.body = JSON.stringify(body);
    headers['Content-Type'] = 'application/json';
  }
  opts.signal = controller.signal;
  const timeout = setTimeout(() => controller.abort(), path.endsWith('-files') ? 120000 :
    path.startsWith('/api/live?') ? 20000 : body ? 30000 : isState ? 18000 : 12000);
  try {
    const response = await fetch(path, opts);
    if (response.status === 401 && issuedTo && issuedTo === token) {
      logout('设备凭证已失效，请重新扫码或配对。');
      throw new Error('设备需要重新配对');
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      const error = new Error(data.error || '请求失败（HTTP ' + response.status + '）');
      error.status = response.status;
      error.delay = data.retry_after;
      throw error;
    }
    if (conditional) {
      const stamp = response.headers.get('X-DriFox-State') || '';
      if (data.unchanged && version && version === stamp) return null;
      if (isState && (!data.snapshot || !Array.isArray(data.windows))) throw new Error('状态信息不完整，请重试');
      data.stamp = stamp;
    }
    return data;
  } catch (err) {
    if (err.name !== 'AbortError' && !(err instanceof TypeError)) throw err;
    if (path.startsWith('/api/send') || path === '/api/steer') throw new Error('未收到发送确认，请先核对会话再重发，草稿已保留。');
    throw new Error(controller.signal.aborted ? '连接超时，请检查电脑和隧道状态' : '无法连接电脑，请检查网络和远程服务');
  } finally { clearTimeout(timeout); }
}

function copyButton(value, label) {
  const button = node('button','复制','copy');
  button.setAttribute('aria-label','复制' + label);
  button.title = '复制' + label;
  button.onclick = async () => {
    const text = value();
    try {
      if (navigator.clipboard) await navigator.clipboard.writeText(text);
      else {
        const field = node('textarea');
        field.value = text;
        field.className = 'sr';
        field.readOnly = true;
        document.body.append(field);
        try {
          field.select();
          if (!document.execCommand('copy')) throw new Error();
        } finally { field.remove(); }
      }
      notify('已复制' + label);
    } catch { notify('浏览器未允许复制，请长按文字选择'); }
  };
  return button;
}

function appendInline(paragraph, value) {
  // Deliberately never interpret HTML. File links are resolved by the existing
  // local-file bridge; ordinary links only allow explicit HTTP(S).
  const parts = String(value || '').split(/(!?\[[^\]]*\]\((?:[^()\n]|\([^()\n]*\))+\)|\*\*[^*]+\*\*|~~[^~]+~~|\x60[^\x60]+\x60|\*[^*\n]+\*|_[^_\n]+_)/g);
  for (const part of parts) {
    const link = part.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
    if (link) {
      const a = node('a',link[1]);
      a.href = link[2];
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      paragraph.append(a);
    } else if (window.remoteFiles?.appendLink(paragraph, part)) {
      continue;
    } else if (part.startsWith('**') && part.endsWith('**')) paragraph.append(node('strong', part.slice(2,-2)));
    else if (part.startsWith('~~') && part.endsWith('~~')) paragraph.append(node('del', part.slice(2,-2)));
    else if (/^\x60.+\x60$/.test(part)) paragraph.append(node('code', part.slice(1,-1)));
    else if (/^(\*[^*]+\*|_[^_]+_)$/.test(part)) paragraph.append(node('em',part.slice(1,-1)));
    else paragraph.append(document.createTextNode(part));
  }
}
function tableCells(line) {
  if (!line?.includes('|')) return null;
  const text=line.trim().replace(/^\|/,'').replace(/(?<!\\)\|$/,'');
  const cells=text.split(/(?<!\\)\|/).map(cell=>cell.trim().replace(/\\\|/g,'|'));
  return cells.length > 1 && cells.length <= 50 ? cells : null;
}
function tableAlignment(line) {
  const cells=tableCells(line);
  if (!cells?.every(c=>/^:?-{3,}:?$/.test(c))) return null;
  return cells.map(c=>c.startsWith(':') && c.endsWith(':') ? 'center' : c.endsWith(':') ? 'right' : 'left');
}
function appendTableRow(parent,cells,align,header,add) {
  const row=node('tr');
  for (const [i,direction] of align.entries()) {
    const cell=node(header?'th':'td',null,'md-align-'+direction);
    if (header) cell.setAttribute('scope','col');
    appendInline(cell,cells[i] || '');
    row.append(cell);
  }
  add(parent,row);
}

function appendReplyLine(container, line, state, partial, nextLine) {
  const fence = String.fromCharCode(96).repeat(3);
  const add = (parent, ...nodes) => {
    parent.append(...nodes);
    if (partial) partial.push(...nodes);
  };
  if (line.trimStart().startsWith(fence)) {
    state.table=null;
    if (state.code) { state.code = null; return; }
    const pre = node('pre');
    const block = state.code = node('code');
    const head = node('div',line.trim().slice(3) || '代码','code-head');
    head.append(copyButton(() => block.textContent.replace(/\n$/, ''),'代码'));
    pre.append(state.code);
    add(container,head,pre);
    return;
  }
  if (state.code) {
    add(state.code,document.createTextNode(line + '\n'));
    return;
  }
  if (state.skipSeparator) { state.skipSeparator=false; return; }
  const cells=tableCells(line);
  if (state.table) {
    if (cells) { appendTableRow(state.table.body,cells,state.table.align,false,add); return; }
    state.table=null;
  }
  const align=cells && tableAlignment(nextLine);
  if (align && align.length===cells.length) {
    const wrapper=node('div',null,'md-table-scroll');
    const table=node('table'), head=node('thead'), body=node('tbody');
    appendTableRow(head,cells,align,true,add);
    table.append(head,body);wrapper.append(table);add(container,wrapper);
    state.table={body,align};
    state.skipSeparator=true;
    return;
  }
  if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
    add(container,node('hr',null,'md-rule'));return;
  }
  const heading=line.match(/^(#{1,6})\s+(.+)$/);
  const item=line.match(/^(\s*)([-*+]|\d+[.)])\s+(.+)$/);
  const quote=line.match(/^>\s*(.+)$/);
  const task=item?.[3].match(/^\[([ xX])\]\s+(.*)$/);
  const paragraph=node(heading?'h'+heading[1].length:quote?'blockquote':'div',null,
    heading?'md-heading':item?'md-list-item':!line?'paragraph-break':'');
  if(item) {
    const level=Math.min(4,Math.floor(item[1].replace(/\t/g,'    ').length/2));
    paragraph.classList.add('md-depth-'+level);
    const marker=node('span',task?(task[1].toLowerCase()==='x'?'☑':'☐'): /^\d/.test(item[2]) ? item[2] : '•','md-marker');
    marker.setAttribute('aria-hidden','true');
    const content=node('span',null,'md-list-content');
    appendInline(content,task?task[2]:item[3]);
    paragraph.append(marker,content);
  } else appendInline(paragraph,heading?.[2] || quote?.[1] || line);
  add(container,paragraph);
}

function appendReply(container, text) {
  const state = {code:null, table:null};
  const lines=String(text || '').split('\n');
  for (let i=0;i<lines.length;i++) appendReplyLine(container,lines[i],state,null,lines[i+1]);
}

// Preserve committed nodes. Keep a two-line lookahead for GFM table headers;
// the incomplete tail remains provisional and can be removed on the next chunk.
function updateStreamingReply(container, text, state = {}) {
  if (!text || !state.previous || !text.startsWith(state.previous.slice(0, state.offset || 0))) {
    container.replaceChildren();
    state = {code:null, table:null, offset:0, previous:'', partial:[]};
  } else {
    for (const el of state.partial || []) el.remove();
    state.partial = [];
  }
  if (!text) return state;
  let end, nextEnd;
  while ((end=text.indexOf('\n',state.offset))>=0 && (nextEnd=text.indexOf('\n',end+1))>=0) {
    appendReplyLine(container,text.slice(state.offset,end),state,null,text.slice(end+1,nextEnd));
    state.offset=end+1;
  }
  const pending=text.slice(state.offset).split('\n'), transient={...state};
  for (let i=0;i<pending.length;i++) appendReplyLine(container,pending[i],transient,state.partial,pending[i+1]);
  state.previous=text;
  return state;
}

function conversationRows(raw) {
  const rows = [];
  let started = false;
  for (const m of raw) {
    if (['user','assistant'].includes(m.role) && m.content?.trim()) {
      const prev = rows.at(-1);
      if (m.role === 'assistant' && prev?.role === 'assistant') prev.content += '\n\n' + m.content;
      else rows.push({index:m.index, role:m.role, content:m.content, continuation:started && m.role === 'assistant'});
      // 工具折叠行只分隔正文段落，下一条用户消息才开启新一轮。
      started = m.role === 'assistant';
    }
    if (typeof inlineTools === 'function') {
      const tools = m.tools || inlineWork?.groups.get(m.index);
      if (tools?.length) rows.push({index:'tools-' + m.index, role:'tools', tools});
    }
  }
  if (typeof inlineTools === 'function' && inlineWork?.groups.has(-1)) {
    rows.unshift({index:'tools-first', role:'tools', tools:inlineWork.groups.get(-1)});
  }
  return rows;
}

function replyText(index) {
  const parts = [];
  for (const m of messages) {
    if (m.index < index) continue;
    if (m.role === 'user') return parts.join('\n\n');
    if (m.role === 'assistant' && m.content?.trim()) parts.push(m.content);
  }
  if (output?.painted) parts.push(output.painted);
  return parts.join('\n\n');
}

function editUserDraft(m) {
  // 只修改当前输入框，不替换历史、发送消息或丢掉尚未发送的草稿。
  if (switching || previewActive || !sessionId || newDraft || sendingSessions.has(sessionId) ||
      !messages.some(item => item.index === m.index && item.role === 'user' && item.content === m.content)) return;
  const input = $('input');
  if (input.disabled || $('composer').hidden) return;
  if (input.value.trim() && input.value !== m.content) {
    notify('请先处理当前输入框中的草稿');
    return;
  }
  input.value = m.content;
  saveDraft(sessionId, input.value);
  fitInput();
  controls();
  input.focus();
  notify('已复制文字到输入框，可修改后发送；原附件需重新选择');
}

async function mutateUserRound(m, operation) {
  const target = sessionId, wid = windowId, version = messageVersion;
  if (switching || previewActive || !online || busy || !version || !target || newDraft ||
      sendingSessions.has(target) || actionsPending.has('session') ||
      !messages.some(item => item.index === m.index && item.role === 'user' && item.content === m.content)) {
    notify('请等待会话空闲并同步后再操作');
    return;
  }
  const input = $('input');
  if (operation === 'undo' && (input.value.trim() || fileDrafts.get(target)?.length)) {
    notify('请先处理当前草稿和附件');
    return;
  }
  const prompt = operation === 'undo' ? '撤销到此条用户消息之前，并把文字放回输入框？此操作不回退文件。' :
    '删除该条用户消息及对应回复？此操作不回退文件。';
  if (!window.confirm(prompt)) return;
  if (target !== sessionId || version !== messageVersion || wid !== windowId) return;
  actionsPending.add('session');
  controls();
  try {
    const data = await api('/api/message/action', {window_id:wid,session_id:target,action:operation,index:m.index,message_version:version});
    if (target === sessionId && wid === windowId) {
      // 历史索引已变化，不能复用旧分页或预览。
      revisionGuard();
      stateTag = messageVersion = '';
      leftEdge = null;
      positions.delete(target);
      conversationPreview.delete(target);
      if (operation === 'undo' && data.draft) {
        if (!input.value.trim()) {
          input.value = data.draft;
          saveDraft(target, data.draft);
          fitInput();
        } else notify('已撤销，请从复制的消息重新填写草稿');
      }
      notify(operation === 'undo' ? '已撤销对话' : '已删除该轮消息');
      await refresh();
    }
  } catch (err) {
    notify(err.message);
    await refresh();
  } finally {
    actionsPending.delete('session');
    controls();
  }
}

function messageRow(m) {
  const row = node('article', null, 'msg ' + m.role);
  const body = node('div', null, 'message-body');
  if (m.role === 'assistant') {
    if (!m.continuation) {
      const label = node('div', 'DriFox', 'role');
      label.append(copyButton(() => replyText(m.index), '回复'));
      row.append(label);
    }
    appendReply(body, m.content);
  } else body.textContent = m.content;
  row.append(body);
  if (m.role === 'user') {
    const actions = node('div',null,'user-actions');
    const edit = node('button','编辑重发','user-action');
    edit.type = 'button';
    edit.title = '复制本条消息文字到输入框，编辑后作为新消息发送；附件需重新选择';
    edit.onclick = () => editUserDraft(m);
    const undo = node('button','撤销到此','user-action');
    undo.type = 'button';
    undo.title = '撤销当前及后续对话，不回退文件';
    undo.onclick = () => mutateUserRound(m,'undo');
    const remove = node('button','删除','user-action');
    remove.type = 'button';
    remove.title = '删除本轮消息，不删除文件';
    remove.onclick = () => mutateUserRound(m,'delete');
    actions.append(copyButton(() => m.content, '消息'), edit, undo, remove);
    row.append(actions);
  }
  return row;
}

function renderMessages(next, reset) {
  const box = $('messages');
  const stick = reset || box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  const list = $('messageRows');
  if (reset) { list.replaceChildren(); messages = []; }
  const rows = new Map(Array.from(list.children, row => [row.dataset.index, row]));
  const visible = conversationRows(next);
  for (const [position,m] of visible.entries()) {
    const key = String(m.index);
    const old = rows.get(key);
    const signature = JSON.stringify(m);
    if (old?.messageSignature !== signature) {
      const row = m.role === 'tools' ? inlineTools(m.tools, old) : messageRow(m);
      row.dataset.index = key;
      row.messageSignature = signature;
      if (old) {
        old.replaceWith(row);
      } else {
        const following = list.children[position];
        list.insertBefore(row, following || null);
      }
    }
    rows.delete(key);
  }

  for (const row of rows.values()) row.remove();
  if (!visible.length && !list.childElementCount) {
    const empty = node('p', next.length ? (busy || next[0].index ? '' : '暂无正文，可在工作记录中查看详情。') : windowId ? '发一条消息，开始这段对话。' : '请先在电脑打开一个会话。', 'empty');
    empty.dataset.index = 'empty';
    list.append(empty);
  }
  messages = next;
  $('live').classList.toggle('continuation', visible.findLast(m => m.role !== 'tools')?.role === 'assistant');
  if (output) paintOutput();
  $('earlierBtn').hidden = !(next[0]?.index > 0);
  if (stick) box.scrollTop = box.scrollHeight;
  syncJump();
}
// 各线路共用增量通道。短暂断线时保留已显示的正文和游标。
let output = null;
function clearOutput() {
  output?.controller.abort();
  output = null;
  $('live').hidden = true;
  $('liveText').replaceChildren();
  $('liveNote').hidden = true;
  $('liveNote').textContent = '';
}
function paintOutput() {
  const box = $('messages');
  const stick = box.scrollHeight - box.scrollTop - box.clientHeight < 90;
  let text = output.text;
  // 工具执行前的文字可能已经写入消息列表，按本轮已显示的正文去掉重叠部分。
  let user = messages.length - 1;
  while (user >= 0 && messages[user].role !== 'user') user--;
  for (const m of messages.slice(user + 1)) {
    if (m.role === 'assistant' && m.content && text.startsWith(m.content)) text = text.slice(m.content.length);
  }
  const count = output.pendingChars;
  $('live').hidden = !text && !count;
  $('liveNote').hidden = !count;
  $('liveNote').textContent = count ? '已生成 ' + count + ' 字，核验后显示正文' : '';
  if (output.painted !== text) {
    output.painted = text;
    output.renderer = updateStreamingReply($('liveText'), text, output.renderer);
  }
  if (stick) box.scrollTop = box.scrollHeight;
  syncJump();
}
function applyPart(current, part) {
  if (part.append && current.position.cursor === part.cursor) current.text += part.text;
  else current.text = part.text;
  current.position = {cursor:part.cursor, offset:part.offset};
  current.pendingChars = part.pending_chars || 0;
  current.updated = Date.now();
  if (!current.frame) current.frame = requestAnimationFrame(() => {
    current.frame = 0;
    if (current === output) paintOutput();
  });
}
// Prefer a single live stream on high-RTT links. Old hosts and buffering
// proxies fall back to the existing cursor-based long-poll path.
async function followLiveStream(current, active) {
  const params = new URLSearchParams({session_id:current.sid, ...current.position,
    pending_chars:current.pendingChars, stream:1});
  const controller=current.controller;
  let timeout, position=current.position;
  const arm = () => { clearTimeout(timeout); timeout=setTimeout(() => controller.abort(), 4000); };
  arm();
  try {
    const res=await fetch('/api/live?'+params,{headers:{Authorization:'Bearer '+token},
      cache:'no-store',signal:controller.signal});
    if (!active() || !res.ok || !res.body || !res.headers.get('Content-Type')?.startsWith('text/event-stream')) return false;
    const reader=res.body.getReader(), decoder=new TextDecoder();
    let buffer='';
    while(active() && !document.hidden) {
      const {done,value}=await reader.read();
      if(done || !active() || document.hidden) return false;
      arm();
      buffer+=decoder.decode(value,{stream:true});
      let split;
      while((split=buffer.indexOf('\n\n'))>=0) {
        const packet=buffer.slice(0,split); buffer=buffer.slice(split+2);
        // A fallback state snapshot may already have moved the cursor. Rejoin
        // from its authoritative position instead of appending stale deltas.
        if(current.position!==position) return false;
        if(!packet.startsWith('data: ')) continue;
        const part=JSON.parse(packet.slice(6));
        if(!part.ok || typeof part.text!=='string' || !Number.isInteger(part.offset)) return false;
        if(!part.running) { stateTag=''; refresh(); return true; }
        applyPart(current,part);
        position=current.position;
      }
      if(buffer.length>4*1024*1024) return false;
    }
  } catch { /* Fall back to long polling with last accepted cursor. */ }
  finally { clearTimeout(timeout); controller.abort(); }
  return false;
}

async function followOutput() {
  if ((output && !output.done) || document.hidden || !token || !sessionId) return;
  if (output?.done) {
    output.done = false;
    output.controller = new AbortController();
  }
  const current = output ||= {
    sid:sessionId, text:'', pendingChars:0, controller:new AbortController(),
    position:{cursor:'', offset:0}, updated:Date.now()
  };
  const reader = current.reader = {};
  const active = () => current === output && current.reader === reader && current.sid === sessionId;
  let retries = 0;
  try {
    if (window.ReadableStream && await followLiveStream(current, active)) return;
    if (!active() || document.hidden) return;
    if (current.controller.signal.aborted) current.controller = new AbortController();
    while (active() && !document.hidden) {
      const position = current.position;
      const params = new URLSearchParams({session_id:current.sid, ...position, pending_chars:current.pendingChars});
      let part;
      try {
        part = await api('/api/live?' + params, undefined, '', current.controller);
        retries = 0;
      } catch {
        if (!active() || document.hidden) return;
        // 正文通道失败时保留当前位置，让下一次状态请求接管，避免反复清空同一条回复。
        current.updated = 0;
        retries = Math.min(retries + 1, 4);
        await new Promise(resolve => setTimeout(resolve, 450 * 2 ** (retries - 1)));
        if (!active() || document.hidden) return;
        current.controller = new AbortController();
        continue;
      }
      if (!active()) return;
      // 状态快照可能已补齐这批文字，丢弃迟到的旧响应。
      if (current.position !== position) continue;
      if (!part.running) {
        stateTag = '';
        // Let the next authoritative snapshot own the hand-off. A failed request
        // must not erase the last displayed partial response.
        refresh();
        return;
      }
      applyPart(current, part);
    }
  } catch {
    if (active()) stateTag = '';
  } finally {
    if (active()) { current.done = true; stateTag = ''; }
  }
}
let readingLatest = true;
function syncJump() {
  const box = $('messages');
  readingLatest = $('jumpBtn').hidden = box.scrollHeight - box.scrollTop - box.clientHeight < 100;
}
function fitInput() {
  const el = $('input');
  el.style.height = '0px';
  const style = getComputedStyle(el);
  const boxExtra = parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth) || 2;
  const maxH = document.body.classList.contains('kb-open') ? 110 : 132;
  el.style.height = Math.min(Math.max(el.scrollHeight + boxExtra, 44), maxH) + 'px';
}
function persistDrafts(id) {
  // 标签页独立恢复。跨标签只合并刚编辑的会话，避免另一个页面把其他草稿覆盖掉。
  const serialize = map => JSON.stringify([...map].slice(-40));
  try { sessionStorage.setItem(DRAFTS_KEY, serialize(drafts)); } catch {}
  if (!id) return;
  try {
    const shared = new Map(JSON.parse(localStorage.getItem(DRAFTS_KEY) || '[]'));
    shared.delete(id);
    if (drafts.has(id)) shared.set(id, drafts.get(id));
    localStorage.setItem(DRAFTS_KEY, serialize(shared));
  } catch { /* 仍可使用当前页面的草稿。 */ }
}
let draftOwner = '';
function switchSessionDraft(nextId, firstSync) {
  const prevOwner = draftOwner;
  const curVal = $('input').value;
  if (prevOwner) {
    if (curVal) drafts.set(prevOwner, curVal);
    else drafts.delete(prevOwner);
  } else if (firstSync && curVal && !drafts.get(nextId)) {
    drafts.set(nextId, curVal);
  }
  if (!prevOwner && curVal) persistDrafts(nextId);
  draftOwner = nextId;
  $('input').value = drafts.get(draftOwner) || '';
  fitInput();
  renderFiles();
}
function saveDraft(id, text) {
  if (!id) return;
  drafts.delete(id);
  if (text) drafts.set(id, text);
  persistDrafts(id);
}

function setNewDraft(draft) {
  newDraft = draft;
  if (!draft) draftSource = '';
  try {
    if (draft) sessionStorage.setItem(NEW_DRAFT_KEY, JSON.stringify(draft));
    else sessionStorage.removeItem(NEW_DRAFT_KEY);
  } catch {}
}
function showNewDraft(wid, sid, project) {
  windowId = wid;
  draftSource = sid;
  $('currentProject').textContent = newDraft.project || project || '等待电脑窗口';
  if (sessionId !== NEW_DRAFT_ID) {
    sessionId = NEW_DRAFT_ID;
    busy = false;
    runId = '';
    leftEdge = null;
    messageVersion = '';
    clearOutput();
    if ($('modelSheet').open) $('modelSheet').close();
    if ($('workSheet').open) $('workSheet').close();
    if (typeof resetInlineWork === 'function') resetInlineWork();
    switchSessionDraft(sessionId, false);
    $('currentTitle').textContent = '新对话草稿';
    $('origin').textContent = '未创建会话';
    $('origin').hidden = false;
    renderPending({}, null);
    renderMessages([], true);
    showWelcome();
  }
  $('modelBtn').firstElementChild.textContent = newDraft.model || '模型';
  $('modelBtn').title = newDraft.model ? '首条消息使用 ' + newDraft.model : '选择新会话模型';
  renderSessionStatus();
  controls();
  status(wid && sid ? '已连接' : '等待电脑窗口', wid && sid ? 'on' : '');
}
function openNewDraft(project = '') {
  if (switching || actionsPending.has('session') || sendingSessions.has(NEW_DRAFT_ID)) return;
  const source = newDraft ? draftSource : sessionId;
  revisionGuard();
  following = false;
  setNewDraft({...newDraft, source, project});
  dismissDrawer();
  showNewDraft(windowId, source, windows.find(w => w.session_id === source)?.project);
  refresh();
}
function showWelcome() {
  const empty = $('messageRows').querySelector('.empty');
  if (!empty) return;
  const logo = node('img');
  logo.src = '/fox.png';
  logo.alt = '';
  empty.replaceChildren(logo, node('strong','想聊点什么？'),node('span','发送消息，或从历史会话继续。'));
  const history = node('button','搜索会话');
  history.onclick = () => { openSidebar(); $('historySearch').focus(); };
  empty.append(history);
}

function controls() {
  const sending = sendingSessions.has(sessionId);
  $('running').hidden = !busy;
  $('steerBtn').disabled = !busy || sending || switching || !online || !$('input').value.trim() || Boolean(fileDrafts.get(sessionId)?.length);
  $('workBtn').disabled = switching || !sessionId || Boolean(newDraft);
  const waiting = !$('pending').hidden && Boolean($('pending').querySelector('form,.actions'));
  if ($('composer').hidden !== waiting) {
    $('composer').hidden = waiting;
    if (!waiting) fitInput();
  }
  $('input').placeholder = busy ? '补充或排队…' : physicalKeyboard.matches ? '给 DriFox 发消息，Shift + Enter 换行' : '给 DriFox 发消息…';
  $('input').disabled = waiting || switching || actionsPending.has('session') || !sessionId;
  $('modelBtn').disabled = waiting || switching || !online || !windowId || !sessionId || (newDraft && (!draftSource || sending));
  $('attachBtn').disabled = switching || sending || !sessionId;
  $('sendBtn').firstElementChild.textContent = sending ? '发送中' : busy ? '排队' : '发送';
  $('sendBtn').setAttribute('aria-busy', String(sending));
  $('sendBtn').disabled = waiting || !online || switching || sending || actionsPending.has('session') || !sessionId || (newDraft && (!windowId || !draftSource)) || !($('input').value.trim() || fileDrafts.get(sessionId)?.length);
  $('stopBtn').disabled = switching || !online || actionsPending.has('/api/interrupt:' + sessionId);
  $('newSessionBtn').disabled = switching || !online || !windowId || !sessionId || sendingSessions.has(NEW_DRAFT_ID) || actionsPending.has('session');
  $('quickNew').disabled = $('newSessionBtn').disabled;
  $('newlineBtn').disabled = $('input').disabled;
  for (const button of $('pending').querySelectorAll('button')) button.disabled = !online || switching || actionsPending.has('pending:' + sessionId);
  $('offline').hidden = !displayFailed && (online || !failures);
}
const answerDrafts = new Map();
function renderPending(pending, win) {
  const key = JSON.stringify([windowId, sessionId, win?.request_id, win?.desktop, win?.permission_id, win?.question_id,
    pending.permission, pending.question?.questions, pending.question?.question, pending.question?.text,
    pending.question?.options, pending.question?.multiple, pending.unavailable, pending.background]);
  if (key === pendingKey) return;
  pendingKey = key;
  const target = {window_id:windowId, session_id:sessionId, request_id:win?.request_id || ''};
  const box = $('pending');
  box.replaceChildren();
  box.scrollTop = 0;
  const perm = pending.permission;
  if (win?.permission_id && perm?.reviewing) {
    box.append(node('p','AI 正在审核这次工具调用。如需你确认，审批卡会在这里出现。'));
  } else if (win?.permission_id && perm && Object.keys(perm).length) {
    const actions = node('div', null, 'actions');
    const toolName = perm.name || perm.tool_name || perm.function?.name || '工具';
    const details = node('details');
    details.append(node('summary', '查看调用详情'), node('pre', JSON.stringify(perm, null, 2)));
    const args = perm.arguments || perm.function?.arguments || {};
    const command = args.command || args.cmd || args.file_path || args.filePath || args.path;
    const heading = node('h3','允许调用「' + toolName + '」？');
    heading.prepend(icon('shield'));
    box.append(heading);
    if (perm.review_note) box.append(node('p', perm.review_note));
    if (perm.workdir) box.append(node('small', '工作目录 · ' + perm.workdir));
    if (command) box.append(node('pre', String(command), 'preview'));
    else details.open = true;
    box.append(details, actions);
    for (const decision of ['allow','deny']) {
      const btn = node('button', decision === 'allow' ? '允许一次' : '拒绝');
      btn.onclick = () => submitAction(btn, '/api/permission', {...target, call_id:win.permission_id, decision});
      actions.append(btn);
    }
  }
  const question = pending.question;
  if (win?.question_id && question && Object.keys(question).length) {
    const form = node('form');
    const draftId = JSON.stringify([sessionId,target.request_id,win.question_id]);
    const answers = answerDrafts.get(draftId) || [];
    const heading = node('h3','需要你的回答');
    heading.prepend(icon('chat'));
    form.append(heading);
    const questions = Array.isArray(question.questions) && question.questions.length ? question.questions :
      [{question:question.question || question.text || '你的回答', options:question.options, multiple:question.multiple}];
    const fields = questions.map((q, i) => {
      const group = node('fieldset');
      q = typeof q === 'string' ? {question:q} : q || {};
      const title = q.question || q.text || q.title || '问题 ' + (i + 1);
      const legend = node('legend',title);
      legend.prepend(node('b',String(i+1)));
      group.append(legend);
      for (const opt of Array.isArray(q.options) ? q.options.filter(Boolean) : []) {
        const label = node('label');
        const choice = node('input');
        choice.type = q.multiple ? 'checkbox' : 'radio';
        choice.name = 'q' + i;
        choice.value = typeof opt === 'string' ? opt : opt.label || opt.text || '';
        choice.checked = Boolean(answers[i]?.selected.includes(choice.value));
        label.append(choice, ' ' + choice.value);
        if (opt.description) label.append(node('small', opt.description));
        group.append(label);
      }
      const input = node('input');
      input.type = 'text';
      input.placeholder = '输入自己的回答';
      input.setAttribute('aria-label', title);
      input.value = answers[i]?.text ?? question.answers?.[i] ?? '';
      group.append(input);
      form.append(group);
      return {group, input, title};
    });
    form.oninput = () => {
      if (answerDrafts.size >= 24 && !answerDrafts.has(draftId)) answerDrafts.delete(answerDrafts.keys().next().value);
      answerDrafts.set(draftId, fields.map(({group,input}) => ({
        selected:[...group.querySelectorAll('input:checked')].map(c => c.value), text:input.value
      })));
    };
    const btn = node('button', '提交回答', 'primary');
    form.append(btn);
    form.onsubmit = e => {
      e.preventDefault();
      const answers = fields.map(({group,input}) => [...group.querySelectorAll('input:checked')].map(c => c.value).concat(input.value.trim()).filter(Boolean).join('、'));
      const missing = answers.findIndex(a => !a);
      if (missing >= 0) {
        const group = fields[missing].group;
        group.querySelector('input').focus({preventScroll:true});
        group.scrollIntoView({block:'center'});
        notify('请回答第 ' + (missing + 1) + ' 题');
        return;
      }
      const text = answers.length === 1 ? answers[0] : answers.map((a,i) => fields[i].title + '：' + a).join('\n');
      submitAction(btn, '/api/question', {...target, call_id:win.question_id, text});
    };
    box.append(form);
  }
  if (pending.unavailable === 'focus' || pending.background) {
    box.append(node('p', pending.background ? '正在同步后台消息。' : '需要电脑上的人工审批卡。'));
    if (pending.unavailable === 'focus') {
      const focus = node('button','在电脑上打开此会话','primary');
      focus.onclick = () => submitAction(focus, '/api/session/focus', target);
      box.append(focus);
    }
  } else if (pending.unavailable) {
    box.append(node('p','电脑正在处理请求，人工确认卡就绪后会自动显示。'));
    const retry = node('button','重新检查');
    retry.onclick = () => refresh();
    box.append(retry);
  }
  box.hidden = !box.childElementCount;
}

function refresh() {
  if (!token || document.hidden) return;
  if (actionsPending.has('session') && switching) return;
  // 切换期间的事件和轮询也要复用在途请求，否则慢线路会不断取消首屏。
  // 切换需要完整快照，不能沿用切换前可能只返回 unchanged 的条件请求。
  if (reading && reading.target === chosen && reading.following === following && reading.switching === switching) {
    queued = true;
    return reading.promise;
  }
  reading?.controller.abort();
  const job = reading = {target:chosen, following, switching, controller:new AbortController()};
  queued = false;
  job.promise = readState(job.controller).finally(() => {
    if (reading !== job) return;
    reading = null;
    if (queued) { queued = false; refresh(); }
  });
  return job.promise;
}

async function readState(controller) {
  if (!token) return;
  const request = ++revision;
  let received = false;
  try {
    const position = output && Date.now() - output.updated >= 1000 ? output.position : null;
    const sync = position ? '&sync_live=1&' + new URLSearchParams(position) : '';
    const target = newDraft ? newDraft.source : chosen;
    const known = !newDraft && messageVersion && !switching && (following || chosen === sessionId);
    const version = known ? '&message_version=' + encodeURIComponent(messageVersion) : '';
    const path = '/api/state?view=chat' + version + sync + (!newDraft && following ? '&follow=1' : target ? '&session_id=' + encodeURIComponent(target) : '');
    const data = await api(path, undefined, online && !switching && path === statePath ? stateTag : '', controller);
    if (request !== revision || !token) return;
    failures = 0;
    pairing.forgetInvitation();
    if (!data) {
      if (busy && !output) stateTag = '';
      if (!newDraft && typeof syncInlineWork === 'function') syncInlineWork();
      return;
    }
    received = true;
    stateTag = data.stamp;
    statePath = path;
    const snap = data.snapshot || {};
    const nextSession = snap.session_id || data.session_id || '';
    const changed = windowId !== data.window_id || sessionId !== nextSession;
    const nextWindows = data.windows || [];
    if (changed && sessionId && sessionId !== NEW_DRAFT_ID && !previewActive) rememberReadingPosition();
    hideSessionPreview();
    for (const prev of windows) {
      const next = nextWindows.find(w => w.session_id === prev.session_id);
      if (next && windowLabel(prev) === '进行中' && windowLabel(next) === '空闲') unread.add(next.session_id);
    }
    desktopId = data.active_session_id || '';
    windows = nextWindows;
    online = true;
    $('offline').hidden = true;
    displayFailed = false;
    $('retryBtn').textContent = '立即重试';
    switching = false;
    if (!newDraft && !chosen && !following && windows.some(w => w.session_id === nextSession && w.desktop)) {
      setNewDraft({source:'', project:''});
    }
    if (newDraft) {
      showNewDraft(data.window_id || '', nextSession, snap.project);
      return;
    }
    windowId = data.window_id || '';
    sessionId = nextSession;
    if (changed && $('modelSheet').open) $('modelSheet').close();
    if (changed && $('workSheet').open) $('workSheet').close();
    if (changed || !data.live) clearOutput();
    $('currentProject').textContent = snap.project || (windowId ? '项目名暂不可用' : '等待电脑窗口');
    if (changed) window.remoteFiles?.scopeChanged?.();
    if (changed || draftOwner !== sessionId) switchSessionDraft(sessionId, draftOwner === '');
    if (!following && sessionId && chosen !== sessionId) {
      if (chosen) notify('原会话已关闭，已切换到可用会话');
      chosen = sessionId;
      try { sessionStorage.setItem(SESSION_KEY, chosen); } catch {}
    }
    unread.delete(sessionId);
    const win = windows.find(w => w.session_id === sessionId);
    $('origin').textContent = win?.desktop ? '电脑当前' : win?.thread ? '网页后台' : '';
    $('origin').hidden = !$('origin').textContent;
    $('currentTitle').textContent = win?.title || snap.name || '选择会话';
    $('modelBtn').firstElementChild.textContent = win?.model || '模型';
    $('modelBtn').title = win?.model ? '切换模型 · ' + win.model : '切换模型';
    if (runId !== (win?.request_id || '')) clearOutput();
    runId = win?.request_id || '';
    busy = ['thinking','streaming','tool_running'].includes(win?.state) && !win?.permission_id && !win?.question_id;
    $('runText').textContent = win?.state === 'thinking' ? '思考中' : '生成中';
    if (win?.queued) $('runText').textContent += ' · 排队 ' + win.queued;
    renderSessionStatus();

    if (typeof syncInlineWork === 'function' && (changed || snap.tool_groups)) {
      resetInlineWork();
      if (!snap.tool_groups && sessionId) inlineWork = {groups:new Map()};
    }
    const saved = changed && positions.get(sessionId);
    if (changed) leftEdge = saved?.leftEdge ?? null;
    const unchanged = !changed && snap.messages_unchanged && snap.message_version === messageVersion;
    const tail = unchanged ? messages : (snap.messages || []);
    if (!unchanged) {
      if (!changed && messageVersion && snap.message_version !== messageVersion &&
          messages.length && (snap.total || 0) <= messages.at(-1).index) {
        leftEdge = null;
        positions.delete(sessionId);
      }
      const older = leftEdge === null ? [] : (saved?.rows || messages).filter(m => m.index >= leftEdge && m.index < snap.offset);
      if (older.length && tail.length && older.at(-1).index + 1 !== tail[0].index) {
        leftEdge = null;
        renderMessages(tail, true);
      } else renderMessages([...older,...tail], changed);
      messageVersion = snap.message_version || '';
    }
    if (typeof syncInlineWork === 'function') syncInlineWork();
    const empty = $('messageRows').querySelector('.empty');
    if (empty && win && !tail.length) {
      if (win.permission_id || win.question_id || win.state === 'question') empty.textContent = '请处理下方请求，对话将继续。';
      else if (busy) empty.textContent = '';
      else showWelcome();
    }
    rememberPreview(sessionId,$('currentTitle').textContent,messages);
    const prevPending = pendingKey;
    renderPending(data.pending || {}, win);
    controls();
    if (changed || (prevPending !== pendingKey && readingLatest)) {
      $('messages').scrollTop = saved?.top ?? $('messages').scrollHeight;
      syncJump();
    }
    if (data.live) {
      if (data.live_part?.running && position && output?.position === position) {
        const part=data.live_part;
        if (part.cursor !== position.cursor || part.offset !== position.offset ||
            (part.pending_chars || 0) !== output.pendingChars) applyPart(output, part);
      }
      followOutput();
    }
    status(!win ? '等待电脑窗口' : win.permission_id ? '等待授权' : win.question_id ? '等待回答' :
      win.state === 'question' ? '等待处理' : win.state === 'error' ? '出错' : busy ? '正在生成' : '已连接', busy ? 'busy' : 'on');
  } catch (err) {
    if (request === revision && token && !document.hidden) {
      stateTag = '';
      displayFailed = received;
      if (displayFailed) {
        // 渲染失败不会靠断开并重连修复。允许手动刷新页面，保留会话草稿。
        $('offlineText').textContent = '已连接电脑，页面显示异常。请刷新页面。';
        $('retryBtn').textContent = '刷新页面';
        online = false;
        controls();
        status('显示异常', '');
        return;
      }
      failures++;
      // 已连接时给一次短暂抖动留出恢复机会。真实断网和首次加载失败即时提示。
      if (online && !switching && navigator.onLine !== false && failures === 1) return;
      online = false;
      $('retryBtn').textContent = '立即重试';
      $('offlineText').textContent = err.message + '。自动重连中，草稿已保留。';
      $('offline').hidden = false;
      status('离线', '');
      $('activity').title = err.message;
      controls();
    }
  }
}

async function submitAction(button, path, body) {
  const fromSheet = $('sheet').contains(button);
  const navigation = path.startsWith('/api/session/');
  const action = navigation ? 'session' : ($('pending').contains(button) ? 'pending' : path) + ':' + body.session_id;
  const epoch = generation;
  if (!online || switching || actionsPending.has(action)) return;
  actionsPending.add(action);
  controls();
  const oldLabel = button.textContent;
  if (action.startsWith('pending:')) button.textContent = '正在提交…';
  if (navigation) { switching = true; revisionGuard(); }
  controls();
  button.disabled = true;
  try {
    const data = await api(path, body);
    if (epoch !== generation) return;
    if (navigation) {
      dismissDrawer();
      actionsPending.delete('session');
      selectSession(data.session_id || '');
      return true;
    }
    if (path === '/api/question') {
      answerDrafts.delete(JSON.stringify([body.session_id,body.request_id,body.call_id]));
      notify('回答已提交到电脑');
    }
    if (path === '/api/permission') notify(body.decision === 'allow' ? '已允许本次调用' : '已拒绝本次调用');
    if (path === '/api/interrupt') notify('已提交停止请求');
    stateTag = '';
    await refresh();
    return true;
  } catch (err) {
    if (navigation) { switching = false; controls(); }
    if (fromSheet) {
      if ($('sheet').open) sheetStatus(err.message);
    } else notify(err.message);
    await refresh();
    return false;
  } finally {
    if (action.startsWith('pending:')) button.textContent = oldLabel;
    actionsPending.delete(action);
    button.disabled = false;
    controls();
  }
}

function scheduleRefresh() {
  if (refreshScheduled) return;
  refreshScheduled = true;
  queueMicrotask(() => { refreshScheduled = false; refresh(); });
}
function handleEvent(event) {
  if (event.type === 'activity' && event.event?.event_type === 'history_changed') {
    const sid = event.event.session_id;
    positions.delete(sid);
    conversationPreview.delete(sid);
    if (sid === sessionId) {
      leftEdge = null;
      messageVersion = '';
      stateTag = '';
      revisionGuard();
      scheduleRefresh();
    }
    queueSidebar();
    return;
  }
  if (event.type === 'windows' || event.type === 'session_state') queueSidebar();
  // Other sessions can also raise or clear the attention counter without opening the drawer.
  if (event.type === 'session_state' || (event.type === 'changed' && event.session_id === sessionId)) {
    scheduleRefresh();
    return;
  }
  if (event.type === 'message' && event.session_id === sessionId) {
    const m = event.message;
    if (!m || !Number.isInteger(m.index)) return;
    const last = messages.at(-1)?.index ?? -1;
    if (m.index < last && !messages.some(row => row.index === m.index)) return;
    if (m.index > last + 1) { refresh(); return; }
    const next = [...messages.filter(old => old.index !== m.index), m].sort((a,b) => a.index-b.index);
    renderMessages(leftEdge === null ? next.slice(-60) : next, false);
  } else if (event.type === 'windows' || (event.type === 'activity' &&
             (event.event?.session_id === sessionId || (!event.event?.session_id &&
              ['permission','question','question_closed','permission_closed'].includes(event.event?.event_type))))) {
    scheduleRefresh();
  }
}

async function listen(epoch) {
  if (!window.ReadableStream) return;
  const controller = new AbortController();
  stream = controller;
  streamStartedAt = Date.now();
  try {
    const res = await fetch('/api/events?view=chat', { headers:{Authorization:'Bearer ' + token}, signal:controller.signal });
    if (!res.ok || !res.body || epoch !== generation || stream !== controller) return;
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let chunk = '';
    stateTag = '';
    refresh();
    while (epoch === generation) {
      const {done, value} = await reader.read();
      if (done || epoch !== generation || stream !== controller) break;
      lastPacket = Date.now();
      chunk += decoder.decode(value, {stream:true});
      let split;
      while ((split = chunk.indexOf('\n\n')) >= 0) {
        const packet = chunk.slice(0, split);
        chunk = chunk.slice(split + 2);
        if (packet.startsWith('data: ')) handleEvent(JSON.parse(packet.slice(6)));
      }
    }
  } catch { /* 窗口重连期间由状态轮询接管。 */ }
  finally {
    if (epoch === generation && stream === controller) { lastPacket = 0; streamStartedAt = 0; stream = null; stateTag = ''; }
  }
}

function logout(message = '') {
  clearOutput();
  document.onvisibilitychange = null;
  generation++;
  revision++;
  clearTimeout(timer);
  stream?.abort();
  stream = null;
  reading?.controller.abort();
  reading = null;
  stateTag = statePath = messageVersion = '';
  failures = 0;
  displayFailed = false;
  busy = switching = queued = false;
  lastPacket = streamStartedAt = 0;
  resumeConnection = null;
  try { localStorage.removeItem(TOKEN_KEY); } catch { /* 存储受限，仍清理内存。 */ }
  online = false;
  $('offline').hidden = true;
  token = chosen = windowId = sessionId = pendingKey = '';
  drafts.clear();
  answerDrafts.clear();
  fileDrafts.clear();
  pickerSession = '';
  $('files').value = '';
  renderFiles();
  try { localStorage.removeItem(DRAFTS_KEY); } catch {}
  try { sessionStorage.removeItem(DRAFTS_KEY); } catch { /* 草稿已从内存清除。 */ }
  draftOwner = '';
  $('input').value = '';
  $('sheet').close();
  window.remoteFiles?.reset();
  $('modelSheet').close();
  $('workSheet').close();
  windows = [];
  messages = [];
  sendingSessions.clear();
  positions.clear();
  conversationPreview.clear();
  hideSessionPreview();
  resetTree();
  if (typeof resetInlineWork === 'function') resetInlineWork();
  unread.clear();
  following = false;
  setNewDraft(null);
  try { sessionStorage.removeItem(SESSION_KEY); } catch {}
  $('sessions').replaceChildren();
  $('sessions').signature = '';
  $('attentionBtn').hidden = true;
  document.title = 'DriFox · 远程对话';
  $('historySearch').value = '';
  projects = [];
  chooseProject('');
  for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
  $('pending').replaceChildren();
  $('messageRows').replaceChildren();
  leftEdge = null;
  $('app').hidden = true;
  $('pair').hidden = false;
  pairing.show(message);
}
function enter() {
  $('pair').hidden = true;
  $('app').hidden = false;
  if (wide.matches) openSidebar();
  fitInput();
  fitScreen();
  const epoch = ++generation;
  let retryAt = 0, cycle = 0, lastCheck = 0;
  async function tick() {
    if (epoch !== generation) return;
    if (document.hidden) return;
    const turn = ++cycle;
    const now = Date.now();
    // A proxy may keep the HTTP connection open while no heartbeat arrives.
    // Resume promptly when the transport stalls, without a tight retry loop.
    if (stream && now - Math.max(lastPacket, streamStartedAt) > 7000) {
      stream.abort();
      stream = null;
      lastPacket = streamStartedAt = 0;
    }
    if (!stream && now >= retryAt) {
      retryAt = now + 4000;
      listen(epoch);
    }
    // 收到响应头不代表事件能穿过代理。只有持续收到心跳的空闲页才降低快照频率。
    if (failures || !lastPacket || now - lastPacket >= 2500 || now - lastCheck >= 6000) {
      lastCheck = now;
      await refresh();
    }
    const retry = failures === 1 && online ? 600 : Math.min(1500 * 2 ** (failures - 1), 15000);
    const delay = failures ? retry : 1500;
    if (turn === cycle && epoch === generation && !document.hidden) timer = setTimeout(tick, delay);
  }
  document.onvisibilitychange = () => {
    clearTimeout(timer);
    if (document.hidden) {
      revision++;
      reading?.controller.abort();
      reading = null;
      queued = false;
      if (output) {
        output.done = true;
        output.reader = null;
        output.controller.abort();
        output.updated = 0;
      }
      stream?.abort();
      stream = null;
      lastPacket = streamStartedAt = 0;
      stateTag = '';
    } else { retryAt = 0; tick(); loadSidebar(); }
  };
  resumeConnection = () => {
    if (epoch !== generation || document.hidden) return;
    clearTimeout(timer);
    stream?.abort();
    stream = null;
    lastPacket = streamStartedAt = retryAt = 0;
    if (output) {
      output.reader = null;
      output.done = true;
      output.controller.abort();
      output.updated = 0;
    }
    stateTag = '';
    tick();
  };
  tick();
}
let projects = [];
function chooseProject(name) {
  $('projectSel').value = name;
  $('projectSel').querySelector('span').textContent = name || '全部项目';
  updateNewLabel();
}
function renderProjects() {
  const filter = $('projectSearch').value.toLowerCase().trim();
  const items = ['', ...projects].filter(name => (name || '全部项目').toLowerCase().includes(filter));
  $('projectList').replaceChildren(...items.map(name => {
    const row = node('button', null, 'item');
    row.append(icon(name ? 'folder' : 'layers'),node('span', name || '全部项目'));
    if (name === $('projectSel').value) {
      row.setAttribute('aria-current','page');
      row.append(icon('check'));
    }
    row.onclick = () => {
      chooseProject(name);
      $('projectSheet').close();
      drawSidebar();
    };
    return row;
  }));
  if (!items.length) $('projectList').append(node('p','未找到项目','empty'));
}
$('projectSel').onclick = () => {
  $('projectSearch').value = '';
  renderProjects();
  $('projectSheet').showModal();
};
$('projectSearch').oninput = renderProjects;
function updateNewLabel() {
  const project = $('projectSel').hidden ? '' : $('projectSel').value;
  $('newSessionBtn').title = project ? '在「' + project + '」新建后台会话' : '新建后台会话';
}
const wide = matchMedia('(min-width: 930px)');
let libraryRequest = null, library = null, sidebarTimer;
const hasTree = typeof treeRows === 'function';
function stopSidebar() {
  clearTimeout(sidebarTimer);
  sidebarTimer = null;
  libraryRequest?.controller.abort();
  libraryRequest = null;
}
function resetTree() {
  library = null;
  stopSidebar();
  if (!hasTree) return;
  state.rows = state.projects = [];
  state.preferences = pendingPrefs = {};
  readPreferences();
  stateRowById.clear();
  teams.clear();
  expanded.clear();
  titleOrders.clear();
  limitedProjects.clear();
  containerKeys.clear();
  placements.clear();
  projectCounts.clear();
  recentLimit = RECENT_LIMIT;
}
async function loadSidebar() {
  if (!$('sheet').open || document.hidden) return;
  // 历史列表可能比刷新间隔更慢。先展示本次结果，再补一次更新。
  if (libraryRequest) { libraryRequest.queued = true; return; }
  const request = libraryRequest = {controller:new AbortController(), queued:false};
  try {
    const data = await api('/api/sidebar', undefined, library?.stamp, request.controller);
    if (request !== libraryRequest || !$('sheet').open) return;
    sheetStatus();
    if (!data) return;
    library = data;
    projects = data.projects;
    if (!projects.includes($('projectSel').value)) chooseProject('');
    renderProjects();
    drawSidebar();
  } catch (err) {
    if (request === libraryRequest && $('sheet').open) {
      sheetStatus(err.message);
      if (!library) $('sessions').querySelector('.empty')?.remove();
    }
  } finally {
    if (request === libraryRequest) {
      libraryRequest = null;
      if (request.queued) queueSidebar();
    }
  }
}
// 桌面重命名、置顶等操作不一定引发运行状态事件。仅在可见时校准，未变化不传整棵树。
setInterval(() => {
  if (online && !sidebarTimer && $('sheet').open && !document.hidden) loadSidebar();
}, 30000);
function queueSidebar() {
  if (!$('sheet').open || sidebarTimer) return;
  sidebarTimer = setTimeout(() => { sidebarTimer = null; loadSidebar(); }, 600);
}
function openSidebar() {
  const panel = $('sheet');
  if (panel.open) return;
  if (wide.matches) {
    const active = document.activeElement;
    panel.show();
    if (active && active !== document.body) active.focus({preventScroll:true});
    else document.activeElement?.blur();
  }
  else panel.showModal();
  $('menuBtn').setAttribute('aria-expanded','true');
  drawSidebar();
  loadSidebar();
}
function dismissDrawer() {
  if (!wide.matches) $('sheet').close();
}
function drawSidebar() {
  if (!$('sheet').open) return;
  const filter = $('projectSel').value;
  const q = $('historySearch').value.trim().toLowerCase();
  const live = new Map(windows.map(w => [w.session_id,w]));
  const known = new Set();
  function decorate(row) {
    const id = row.session_id;
    known.add(id);
    const win = live.get(id);
    return {...row, selected:id === sessionId,
      state:win ? (win.permission_id || win.question_id ? 'question' : win.state) : row.state};
  }
  const rows = (library?.rows || []).map(row => {
    const item = decorate(row);
    if (row.team) item.members = row.members.map(decorate);
    return item;
  });
  // 尚未持久化的桌面/网页会话沿用临时会话位置，首次入库后按同一个 ID 合并。
  for (const w of windows) {
    if (!known.has(w.session_id) && (!filter || w.project === filter)) {
      rows.unshift(decorate({id:w.session_id,session_id:w.session_id,project:w.project || '',
        title:w.title || '新会话',temp:!filter}));
    }
  }
  let items;
  if (hasTree) {
    Object.assign(state,{rows, projects, filter, filterAll:'', preferences:library?.preferences || {}});
    stateRowById = new Map(rows.map(r => [r.id,r]));
    readPreferences();
    limitedProjects.clear();
    items = treeRows();
  }
  if (q || !hasTree) {
    items = rows.filter(r => filter ? r.project === filter : !hasTree || !prefs.hidden.includes(r.project))
      .flatMap(r => r.team && r.members.length ? r.members.map(m => ({...m,project:r.project,title:m.name || m.title,parent:r.title})) : [r])
      .filter(r => [r.title,r.parent,r.project,r.desc,hasTree && nameOf(r.project)].some(t => t && t.toLowerCase().includes(q)))
      .map(r => ({...r,flat:true,kind:'history'}));
  }
  const list = $('sessions');
  const top = list.scrollTop;
  list.replaceChildren(...items.map(item => sidebarRow(item,live)));
  if (!items.length) {
    const text = !library ? '正在读取会话列表…' : q ? '没有匹配的会话' : '暂无会话';
    list.append(node('p',text,'empty'));
  }
  list.scrollTop = top;
}
function sidebarRow(item,live) {
  const {kind,id,title,folded} = item;
  if (kind === 'empty') return node('p',id === 'empty' ? '暂无会话' : '这里还没有会话','empty');
  const btn = node('button',null,'tree-' + kind);
  if (kind === 'label' || kind === 'project') {
    const key = kind === 'label' ? 'collapsed' : 'folded';
    btn.append(icon('right'));
    btn.setAttribute('aria-expanded',String(!folded));
    if (kind === 'project') btn.append(icon('folder'));
    btn.append(node('span',title));
    if (item.waitCount || item.runCount) btn.append(node('small',item.waitCount ? item.waitCount+' 待处理' : item.runCount+' 进行中'));
    btn.onclick = () => {
      pendingPrefs[key] = folded ? prefs[key].filter(k => k !== id) : [...prefs[key],id];
      drawSidebar();
    };
  } else if (kind === 'more') {
    btn.textContent = item.full ? '收起' : '展开更多 · ' + item.remaining;
    btn.onclick = () => {
      if (item.zone === 'recent') recentLimit = item.full ? RECENT_LIMIT : recentLimit + RECENT_STEP;
      else expanded.set(id,item.full ? 4 : item.count + 10);
      drawSidebar();
    };
  } else if (item.team) {
    const key = teamKey(item);
    btn.append(icon('right'),node('span',title),node('small',item.members.length+' 位成员'));
    btn.setAttribute('aria-expanded',String(item.opened));
    btn.onclick = () => { if (!teams.delete(key)) teams.add(key); drawSidebar(); };
  } else {
    const sid = item.session_id;
    const w = live.get(sid);
    const status = windowLabel(w || item);
    const label = status !== '空闲' ? status : sid !== sessionId && (unread.has(sid) || item.unread) ? '新回复' :
      w?.desktop ? '电脑当前' : w?.thread ? '网页后台' : '';
    const caption = title || w?.title || '新会话';
    btn.dataset.state = label;
    btn.dataset.sid = sid;
    btn.classList.toggle('nested',!item.flat);
    if (sid === sessionId) btn.setAttribute('aria-current','page');
    btn.append(node('span',caption));
    const badge = w?.desktop && label !== '电脑当前' ? '电脑 · ' + label : label;
    if (badge || item.meta) btn.append(node('small',badge || item.meta));
    btn.title = [item.project,caption,label,item.meta].filter(Boolean).join(' · ');
    btn.disabled = !sid;
    btn.onclick = () => {
      if (w) { dismissDrawer(); selectSession(sid); }
      else submitAction(btn,'/api/session/select',{window_id:windowId,session_id:sid});
    };
  }
  return btn;
}
$('menuBtn').onclick = () => $('sheet').open ? $('sheet').close() : openSidebar();
$('closeBtn').onclick = () => $('sheet').close();
$('refreshBtn').onclick = () => { refresh(); loadSidebar(); };
$('historySearch').oninput = () => { drawSidebar(); $('sessions').scrollTop = 0; };
$('sheet').addEventListener('close', () => {
  if ($('sheet').open) return;
  $('menuBtn').setAttribute('aria-expanded','false');
  sheetStatus();
  stopSidebar();
});
wide.addEventListener('change', () => {
  $('sheet').close();
  if (wide.matches && !$('app').hidden) openSidebar();
});

const paths = {
  upload:'M4 16v4h16v-4 M12 16V4 M6 10l6-6 6 6',
  download:'M4 16v4h16v-4 M12 3v12 M6 9l6 6 6-6',
  back:'M15 5l-7 7 7 7',
  document:'M5 3h9l5 5v13H5z M13 3v6h6 M9 13h6 M9 17h4',
  photo:'M3 5h18v14H3z M3 16l5-5 5 5 3-3 5 5 M15 9h.1',
  layers:'M12 3 2 8l10 5 10-5z M3 12l9 5 9-5 M3 16l9 5 9-5',
  search:'M18 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M16 15l5 6',
  close:'M6 6l12 12M6 18 18 6', plus:'M12 5v14M5 12h14', right:'m9 6 6 6-6 6',
  folder:'M3 19V5q0-1 1-1h5l3 3h8q1 0 1 1v11q0 1-1 1H4q-1 0-1-1 M3 10h18',
  chat:'M20 14a4 4 0 0 1-4 4H9l-5 3V7a4 4 0 0 1 4-4h8a4 4 0 0 1 4 4z M8 9h8 M8 13h5',
  work:'M8 5h12M8 12h12M8 19h12M4 5h.2M4 12h.2M4 19h.2',
  screen:'M3 4h18v13H3z M9 21h6 M12 17v4', check:'m4 12 5 5L20 6',
  logout:'M10 4H4v16h6 M10 12h11 M16 7l5 5-5 5',
  refresh:'M20 5v5h-5 M4 19v-5h5 M4 10a8 8 0 0 1 16-1M20 14a8 8 0 0 1-16 1',
  sun:'M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1',
  edit:'M4 20h4L21 7l-4-4L4 16z M14 6l4 4',
  terminal:'m5 7 5 5-5 5M13 17h7', shield:'M12 2 3 6v5q1 7 9 11 8-4 9-11V6z M8 12l3 3 5-6'
};
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  const path = document.createElementNS(svg.namespaceURI,'path');
  svg.setAttribute('viewBox','0 0 24 24');
  svg.setAttribute('aria-hidden','true');
  svg.setAttribute('class','glyph');
  path.setAttribute('d',paths[name]);
  svg.append(path);
  return svg;
}
for (const el of document.querySelectorAll('[data-icon]')) {
  el.prepend(icon(el.dataset.icon));
  if (el.dataset.icon === 'close') el.onclick = () => el.closest('dialog').close();
}
for (const panel of document.querySelectorAll('dialog')) {
  if (panel.id === 'fileSheet') continue;
  panel.addEventListener('click', e => {
    if (e.target !== panel) return;
    const rect = panel.getBoundingClientRect();
    if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) panel.close();
  });
}

let modelTarget = null;
function paintModels() {
  const target = modelTarget;
  const list = $('modelList');
  const q = $('modelSearch').value.trim().toLowerCase();
  const matches = text => text.toLowerCase().includes(q);
  const items = [];
  for (const provider of target.providers) {
    if (target.filter && target.filter !== provider.id) continue;
    const models = provider.models.filter(name => matches(name + ' ' + provider.label));
    if (!models.length) continue;
    const header = node('h3',provider.label);
    header.append(node('small',String(models.length)));
    items.push(header);
    for (const name of models) {
      const row = node('button',null,'item model-option');
      row.dataset.provider = provider.id;
      row.dataset.model = name;
      const selected = name === target.name && target.provider === provider.id;
      row.setAttribute('aria-pressed',String(selected));
      const mark = node('i',null,'model-mark');
      mark.append(icon('layers'));
      row.append(mark,node('span',name));
      if (target.current === name && target.currentProvider === provider.id) row.append(node('small','当前'));
      row.append(icon('check'));
      row.onclick = () => {
        if (target.saving) return;
        target.name = name;
        target.provider = provider.id;
        list.querySelector('[aria-pressed=true]')?.setAttribute('aria-pressed','false');
        row.setAttribute('aria-pressed','true');
        $('modelStatus').textContent = provider.label + ' · ' + name;
        $('modelStatus').className = '';
        $('modelApply').disabled = false;
      };
      items.push(row);
    }
  }
  list.replaceChildren(...items);
  if (!items.length) list.append(node('p', q ? '没有匹配项，换个关键词试试' : '此服务商暂无可用模型','empty'));
  list.scrollTop = 0;
}
function paintEffort(target, effort) {
  target.effort = effort;
  const select = $('effortSelect');
  $('effortRow').hidden = !effort?.values?.length;
  select.replaceChildren();
  if (!effort?.values?.length) return;
  const labels = {minimal:'极低',low:'低',medium:'中',high:'高',xhigh:'超高',max:'最高',none:'不思考'};
  const label = value => labels[value] || value;
  select.add(new Option(effort.value && !effort.override ? '跟随模型 · ' + label(effort.value) : '跟随模型默认', ''));
  for (const value of effort.values) select.add(new Option(label(value), value));
  select.value = effort.override || '';
}
$('effortSelect').onchange = async () => {
  const t = modelTarget, select = $('effortSelect');
  if (!t?.effort || t.saving || t.window_id !== windowId || t.session_id !== sessionId) return;
  t.saving = true;
  select.disabled = $('modelApply').disabled = true;
  try {
    const result = await api('/api/effort',{window_id:t.window_id,session_id:t.session_id,
      provider:t.effort.provider,model:t.effort.model,effort:select.value});
    if (t !== modelTarget) return;
    paintEffort(t, result.effort);
    $('modelStatus').className = '';
    $('modelStatus').textContent = '思考强度已更新，下次回复生效';
  } catch (err) {
    if (t !== modelTarget) return;
    select.value = t.effort.override || '';
    $('modelStatus').className = 'error';
    $('modelStatus').textContent = err.message;
  } finally {
    if (t === modelTarget) {
      t.saving = false;
      select.disabled = false;
      $('modelApply').disabled = !t.name || (t.name === t.current && t.provider === t.currentProvider);
    }
  }
};
async function loadModels() {
  const target = modelTarget = {window_id:windowId,session_id:newDraft ? draftSource : sessionId,draft:newDraft,filter:'',providers:[]};
  $('providers').replaceChildren();
  $('modelList').replaceChildren();
  $('modelApply').disabled = true;
  $('modelApply').textContent = target.draft ? '用于新会话' : '应用到此会话';
  $('modelStatus').className = '';
  $('modelStatus').textContent = '正在读取模型…';
  $('modelSearch').value = '';
  $('effortSelect').disabled = false;
  paintEffort(target, null);
  const scope = new URLSearchParams({window_id:target.window_id,session_id:target.session_id});
  if (!target.draft) api('/api/effort?' + scope).then(data => {
    if (target === modelTarget && $('modelSheet').open) paintEffort(target, data.effort);
  }).catch(() => { /* Old hosts and models without effort keep the selector hidden. */ });
  try {
    const data = await api('/api/models?' + new URLSearchParams({window_id:target.window_id,session_id:target.session_id,catalog:1}));
    if (modelTarget !== target || !$('modelSheet').open || (target.draft && (newDraft !== target.draft || draftSource !== target.session_id || windowId !== target.window_id))) return;
    if (!data.providers.length) throw new Error('请先在电脑配置聊天服务商');
    if (!data.providers.every(p => Array.isArray(p.models))) throw new Error('请更新并重启电脑端');
    target.providers = data.providers.sort((a,b) => Number(b.id === data.provider) - Number(a.id === data.provider));
    target.provider = target.currentProvider = target.draft?.provider || data.provider;
    target.name = target.current = target.draft?.model || data.current;
    for (const p of [{id:'',label:'全部'}, ...target.providers]) {
      const btn = node('button',p.label);
      btn.setAttribute('aria-pressed',String(!p.id));
      btn.onclick = () => {
        if (target.saving) return;
        $('providers').querySelector('[aria-pressed=true]').setAttribute('aria-pressed','false');
        btn.setAttribute('aria-pressed','true');
        target.filter = p.id;
        paintModels();
      };
      $('providers').append(btn);
    }
    $('modelStatus').textContent = target.draft ? (target.name ? '首条消息 · ' + target.name : '选择首条消息使用的模型') : data.current ? '当前 · ' + data.current : '选择下次回复使用的模型';
    paintModels();
    if (target.draft) $('modelApply').disabled = !target.providers.some(p => p.id === target.provider && p.models.includes(target.name));
    $('modelList').querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest'});
  } catch (err) {
    if (target !== modelTarget) return;
    $('modelStatus').textContent = err.message;
    const retry = node('button','重新加载','retry');
    retry.onclick = loadModels;
    $('modelList').replaceChildren(retry);
  }
}
$('modelSearch').oninput = () => { if (modelTarget) paintModels(); };
$('modelBtn').onclick = () => {
  $('modelScope').textContent = $('currentTitle').textContent;
  $('modelSheet').showModal();
  loadModels();
};
$('modelSheet').onclose = () => { modelTarget = null; };
$('modelApply').onclick = async () => {
  const t = modelTarget;
  if (!t || t.saving || !t.name || t.window_id !== windowId) return;
  if (t.draft) {
    if (newDraft !== t.draft || sessionId !== NEW_DRAFT_ID || draftSource !== t.session_id ||
        sendingSessions.has(NEW_DRAFT_ID) || !t.providers.some(p => p.id === t.provider && p.models.includes(t.name))) return;
    setNewDraft({...newDraft, provider:t.provider, model:t.name});
    $('modelBtn').firstElementChild.textContent = t.name;
    $('modelBtn').title = '首条消息使用 ' + t.name;
    $('modelSheet').close();
    notify('新会话将使用 ' + t.name);
    return;
  }
  if (newDraft || t.session_id !== sessionId) return;
  t.saving = true;
  $('effortSelect').disabled = true;
  $('modelApply').disabled = true;
  $('modelApply').textContent = '应用中…';
  try {
    const data = await api('/api/model',{window_id:t.window_id,session_id:t.session_id,provider:t.provider,model:t.name});
    if (t !== modelTarget) return;
    revisionGuard();
    stateTag = '';
    await refresh();
    if (t !== modelTarget) return;
    const actual = windows.find(w => w.session_id === t.session_id);
    if (actual?.model !== t.name || actual.config_id !== t.provider) throw new Error('未确认模型已切换，请刷新后重试');
    $('modelSheet').close();
    notify('下一次回复使用 ' + data.model);
  } catch (err) {
    if (t !== modelTarget) return;
    $('modelStatus').className = 'error';
    $('modelStatus').textContent = err.message;
    t.saving = false;
    $('modelApply').textContent = '重试';
    $('modelApply').disabled = false;
    $('effortSelect').disabled = false;
  }
};

function windowLabel(row) {
  if (row.permission_id) return '待授权';
  if (row.question_id) return '待回答';
  if (row.state === 'question') return '待处理';
  if (row.state === 'error') return '出错';
  if (['streaming','thinking','tool_running'].includes(row.state)) return '进行中';
  return '空闲';
}

function renderSessionStatus() {
  const rows = windows.map(w => ({...w, label:windowLabel(w)}));
  const order = ['待授权','待回答','待处理','进行中','出错','空闲'];
  const count = rows.filter(w => order.indexOf(w.label) < 3).length;
  const others = rows.filter(w => w.session_id !== sessionId && order.indexOf(w.label) < 3);
  const reminder = $('attentionBtn');
  reminder.hidden = !others.length;
  reminder.textContent = others.length > 1 ? others.length + ' 个其他会话待处理，点此查看 ›' :
    others.length ? others[0].label + ' · ' + (others[0].title || '其他会话') + '  ›' : '';
  reminder.onclick = () => {
    if (others.length !== 1) {
      $('historySearch').value = '';
      chooseProject('');
      openSidebar();
      drawSidebar();
      const target = Array.from($('sessions').querySelectorAll('[data-sid]')).find(el => others.some(w => w.session_id === el.dataset.sid));
      if (target) target.scrollIntoView({block:'center'});
      else { dismissDrawer(); selectSession(others[0].session_id); }
      return;
    }
    selectSession(others[0].session_id);
  };
  document.title = (count ? '(' + count + ' 个待处理) ' : '') + 'DriFox · 远程对话';
  const signature = JSON.stringify([sessionId,rows.map(r => [r.session_id,r.label,r.title,r.desktop,r.thread]),[...unread]]);
  if ($('sessions').signature !== signature) {
    $('sessions').signature = signature;
    drawSidebar();
    queueSidebar();
  }
  $('followBtn').querySelector('span').textContent = following ? '取消跟随' : '跟随电脑';
  $('followBtn').setAttribute('aria-pressed',String(following));
}
$('workBtn').onclick = () => {
  if (typeof showWork !== 'function') { notify('工作记录未能加载，请刷新页面后重试'); return; }
  $('workScope').textContent = $('currentTitle').textContent;
  $('workSheet').showModal();
  showWork(false);
  loadWork();
};
$('allWork').onclick = () => showWork(false);
$('diffWork').onclick = () => showWork(true);
$('olderWork').onclick = () => loadWork(true);
$('workClose').onclick = () => $('workSheet').close();
$('workSheet').onclose = () => clearWork();
$('earlierBtn').onclick = async () => {
  const button = $('earlierBtn');
  const target = sessionId;
  const before = messages[0]?.index;
  const box = $('messages');
  button.disabled = true;
  try {
    const params = new URLSearchParams({window_id:windowId, session_id:target, before, view:'chat'});
    const page = await api('/api/messages?' + params);
    if (target !== sessionId || messages[0]?.index !== before || !page.messages.length) return;
    const anchor = $('messageRows').firstElementChild;
    const top = anchor?.getBoundingClientRect().top;
    leftEdge = page.messages[0].index;
    renderMessages([...page.messages,...messages], false);
    if (anchor?.isConnected) box.scrollTop += anchor.getBoundingClientRect().top - top;
    else box.scrollTop = 0;
    syncJump();
  } catch (err) { notify(err.message); }
  finally { button.disabled = false; }
};
$('messages').onscroll = syncJump;
$('jumpBtn').onclick = () => { $('messages').scrollTop = $('messages').scrollHeight; };
$('retryBtn').onclick = async () => {
  if (displayFailed) { location.reload(); return; }
  $('retryBtn').disabled = true;
  try { await refresh(); } finally { $('retryBtn').disabled = false; }
};
window.addEventListener('online', () => resumeConnection ? resumeConnection() : refresh());
$('followBtn').onclick = () => { dismissDrawer(); selectSession(following ? sessionId : ''); };
$('quickNew').onclick = () => openNewDraft();
$('newSessionBtn').onclick = () => openNewDraft($('projectSel').hidden ? '' : $('projectSel').value);
$('logoutBtn').onclick = () => $('logoutSheet').showModal();
$('logoutCancel').onclick = () => $('logoutSheet').close();
$('logoutConfirm').onclick = async () => {
  $('logoutSheet').close();
  const btn = $('logoutBtn');
  btn.disabled = true;
  try { await api('/api/unpair', {}); logout('此设备已断开。'); }
  catch (err) { if (token && $('sheet').open) sheetStatus(err.message); }
  finally { btn.disabled = false; }
};
$('stopBtn').onclick = () => submitAction($('stopBtn'), '/api/interrupt', {window_id:windowId, session_id:sessionId, request_id:runId});
function renderFiles() {
  const list = $('fileList');
  const files = fileDrafts.get(sessionId) || [];
  list.replaceChildren(...files.map((file, index) => {
    const item = node('li');
    const remove = node('button', '×');
    remove.setAttribute('aria-label', '移除 ' + file.name);
    remove.disabled = sendingSessions.has(sessionId);
    remove.onclick = () => {
      files.splice(index, 1);
      if (!files.length) fileDrafts.delete(sessionId);
      renderFiles();
      controls();
    };
    item.append(node('span', file.name), remove);
    return item;
  }));
  list.hidden = !files.length;
}
$('attachBtn').onclick = () => { pickerSession = sessionId; $('files').click(); };
$('files').onchange = e => {
  const selected = [...e.target.files];
  e.target.value = '';
  if (!selected.length) return;
  if (pickerSession !== sessionId || !sessionId) { notify('会话已切换，请重新选择附件'); return; }
  const files = [...(fileDrafts.get(sessionId) || []), ...selected];
  if (files.length > 8 || files.reduce((sum, file) => sum + file.size, 0) > 16 * 1024 * 1024) {
    notify('每条消息最多 8 个附件，合计不超过 16 MiB');
    return;
  }
  fileDrafts.set(sessionId, files);
  renderFiles();
  controls();
};
function encodeFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({name:file.name, data:reader.result.split(',')[1]});
    reader.onerror = () => reject(new Error('无法读取 ' + file.name + '，请重新选择'));
    reader.readAsDataURL(file);
  });
}
async function sendMessage(steer) {
  const input = $('input');
  const draft = input.value;
  const target = sessionId;
  const starting = newDraft;
  const body = {window_id:windowId, session_id:starting ? draftSource : target, text:draft.trim()};
  if (starting) {
    body.project = starting.project;
    if (starting.provider && starting.model) {
      body.provider = starting.provider;
      body.model = starting.model;
    }
  }
  if (steer) body.request_id = runId;
  const files = fileDrafts.get(target);
  const epoch = generation;
  if ($('sendBtn').disabled || !online || switching || sendingSessions.has(target) || !body.session_id || !body.window_id || !(draft.trim() || files?.length) || (steer && (!busy || files?.length))) return;
  const wasBusy = busy;
  sendingSessions.add(target);
  renderFiles();
  controls();
  try {
    if (files?.length) body.files = await Promise.all(files.map(encodeFile));
    if (epoch !== generation) return;
    const path = steer ? '/api/steer' : '/api/send' + (starting ? '-new' : '') + (body.files ? '-files' : '');
    const data = await api(path, body);
    if (starting && !data.session_id) throw new Error('未收到新会话确认，草稿已保留。');
    if (epoch !== generation) return;
    fileDrafts.delete(target);
    $('toast').hidden = true;
    if (steer) notify('已提交本轮补充，若本轮已结束则不会自动续发。');
    else if (wasBusy) notify('已提交到该会话的发送队列');
    if (drafts.get(target) === draft) saveDraft(target, '');
    if (target === sessionId && input.value === draft) { input.value = ''; fitInput(); }
    if (starting && starting === newDraft) selectSession(data.session_id);
    else await refresh();
  } catch (err) { if (epoch === generation) { notify(err.message); await refresh(); } }
  finally { if (epoch === generation) { sendingSessions.delete(target); renderFiles(); controls(); } }
}
$('sendBtn').addEventListener('mousedown', e => e.preventDefault());
$('sendBtn').onclick = () => sendMessage(false);
$('steerBtn').onclick = () => sendMessage(true);
$('input').oninput = e => {
  saveDraft(sessionId, e.target.value);
  fitInput();
  controls();
};
const physicalKeyboard = matchMedia('(hover: hover) and (pointer: fine)');
let composing = false;
let lastComposeEnd = 0;
let shiftReturn = false;
$('input').addEventListener('compositionstart', () => { composing = true; });
$('input').addEventListener('compositionend', () => { composing = false; lastComposeEnd = Date.now(); });


function isSendingKey(e) {
  if (e.key !== 'Enter' || e.shiftKey || e.altKey || e.repeat) return false;
  // 中文拼音上屏确认：iOS / Safari / Chrome 各浏览器对 isComposing 的实现时序不同，多重兜底。
  if (e.isComposing || e.keyCode === 229 || composing || Date.now() - lastComposeEnd < 150) return false;
  return true;
}
$('input').onkeydown = e => {
  shiftReturn = e.key === 'Enter' && (e.shiftKey || e.altKey);
  if (!isSendingKey(e)) return;
  e.preventDefault();
  sendMessage(false);
};
// iOS / Android 原生软键盘的 Return 很多时候不走可拦截的 keydown，而是直接发送 inputType=insertLineBreak 的 beforeinput。
// 双保险拦截此事件：非换行按钮主动插入、非 Shift 修饰、非中文组合输入时，一律转为发送。
$('input').addEventListener('keyup', () => { shiftReturn = false; });
$('input').addEventListener('beforeinput', e => {
  if (shiftReturn || e.inputType !== 'insertLineBreak' || !e.cancelable) return;
  if (e.isComposing || composing || Date.now() - lastComposeEnd < 150) return;
  if (!$('input').value.trim() && !fileDrafts.get(sessionId)?.length) return;
  e.preventDefault();
  sendMessage(false);
});

// 独立换行按钮：在光标位置插入换行，不去碰原生输入法组合状态。
$('newlineBtn').onclick = () => {
  const el = $('input');
  if (el.disabled) return;
  const start = el.selectionStart ?? el.value.length;
  const end = el.selectionEnd ?? el.value.length;
  if (el.value.length >= 29999) return;
  el.value = el.value.slice(0, start) + '\n' + el.value.slice(end);
  el.selectionStart = el.selectionEnd = start + 1;
  el.focus({preventScroll:true});
  saveDraft(sessionId, el.value);
  fitInput();
  controls();
};

const themes = {auto:'跟随系统', light:'浅色', dark:'深色'};
const dark = matchMedia('(prefers-color-scheme: dark)');
let theme = 'auto';
try { theme = localStorage.getItem('drifox_remote_theme') || theme; } catch {}
function paintTheme() {
  const mode = theme === 'auto' ? (dark.matches ? 'dark' : 'light') : theme;
  document.documentElement.dataset.theme = mode;
  document.querySelector('meta[name=theme-color]').content = mode === 'dark' ? '#19191b' : '#fcfbf9';
  $('themeBtn').querySelector('span').textContent = themes[theme];
}
$('themeBtn').onclick = () => {
  $('themes').replaceChildren(...Object.entries(themes).map(([id,label]) => {
    const btn = node('button',null,'theme-option');
    const sample = node('i',null,'theme-sample ' + id);
    sample.append(node('b'),node('b'),node('b'));
    btn.append(sample,node('span',label));
    btn.setAttribute('aria-pressed',String(theme === id));
    btn.onclick = () => {
      theme = id;
      try { localStorage.setItem('drifox_remote_theme',theme); } catch {}
      paintTheme();
      $('themeSheet').close();
    };
    return btn;
  }));
  $('themeSheet').showModal();
};
dark.addEventListener('change',paintTheme);
paintTheme();

// 软键盘升起时，将输入区锁死在可见视口内。用 absolute + translate3d 抵消布局视口被 Safari 上推/缩放的偏移。
function fitScreen() {
  const app = $('app');
  if (!app || app.hidden) return;
  const view = window.visualViewport;

  if (!view) {
    document.body.classList.remove('kb-open');
    app.style.height = '';
    app.style.transform = '';
    return;
  }
  const layoutH = document.documentElement.clientHeight || window.innerHeight;
  const top = Math.max(0, view.offsetTop || 0);
  // iOS 放大（pinch zoom）时 scale != 1，仅在接近 1 倍时接受视觉视口高度。
  const h = view.scale > 1.08 ? layoutH : view.height;
  // 键盘高度 = 布局视口底部 - 视觉视口底部（而不是盲减 innerHeight，避免地址栏隐藏误判）
  const visibleBottom = view.offsetTop + view.height;
  const kbOcclusion = Math.max(layoutH - visibleBottom, window.innerHeight - (view.offsetTop + view.height));
  const isKbOpen = kbOcclusion > 90 || (top > 90 && document.activeElement === $('input'));
  document.body.classList.toggle('kb-open', isKbOpen);
  document.documentElement.style.setProperty('--vv-h', Math.round(h) + 'px');
  document.documentElement.style.setProperty('--vv-t', Math.round(top) + 'px');
  const box = $('messages');
  const stick = readingLatest || box.scrollHeight - box.scrollTop - box.clientHeight < 120;
  if (stick) box.scrollTop = box.scrollHeight;
  syncJump();
}
window.visualViewport?.addEventListener('resize', fitScreen);
window.visualViewport?.addEventListener('scroll', fitScreen, {passive:true});
window.addEventListener('resize', fitScreen);
window.addEventListener('orientationchange', () => setTimeout(fitScreen, 120));
window.addEventListener('pageshow', fitScreen);
$('input').addEventListener('focus', () => {
  setTimeout(fitScreen, 50);
  setTimeout(fitScreen, 300);
  setTimeout(fitScreen, 600);
});
$('input').addEventListener('blur', () => {
  setTimeout(fitScreen, 120);
  setTimeout(fitScreen, 400);
});

const pairing = setupPairing(api, value => {
  token = value;
  try { localStorage.setItem(TOKEN_KEY, token); }
  catch { notify('浏览器限制了存储，刷新后需重新配对'); }
  enter();
});
if (token) enter();
else pairing.show();
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
