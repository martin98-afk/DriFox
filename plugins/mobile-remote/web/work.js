'use strict';
// 只展示当前会话已收到的工具记录与差异片段，不主动读取电脑上的文件。
function parseArguments(call) {
  try {
    const data = JSON.parse(call.arguments);
    return data && typeof data === 'object' ? data : {};
  } catch { return {}; }
}

function collectWork(rows) {
  const calls = new Map(), tools = [], diffs = [];
  for (const row of rows) {
    for (const call of row.tool_calls || []) {
      const args = parseArguments(call);
      const file = String(args.file_path || args.filePath || args.path || '');
      const title = [call.name || '工具', file].filter(Boolean).join(' · ');
      const item = {title, input:call.arguments + (call.truncated ? '\n…参数已截断' : ''), output:null};
      tools.push(item);
      if (call.id) calls.set(call.id, item);
      const old = args.old_string ?? args.oldString, next = args.new_string ?? args.newString;
      if (typeof old === 'string' && typeof next === 'string') {
        const lines = (text, prefix) => text ? text.split('\n').map(line => prefix + line) : [];
        diffs.push({title:'编辑请求 · ' + title, lines:[...lines(old,'-'), ...lines(next,'+')]});
      } else if (typeof args.patch === 'string') {
        diffs.push({title:'补丁请求 · ' + title, lines:args.patch.split('\n')});
      }
    }
    const content = row.content || '';
    if (row.role === 'tool') {
      const call = calls.get(row.tool_call_id);
      if (call) call.output = content;
      else tools.push({title:row.name || '工具输出', input:'', output:content});
      if (/^(diff --git |@@ -\d|--- [^\n]+\n\+\+\+ )/m.test(content)) {
        diffs.push({title:'工具输出 · ' + (call?.title || row.name || '差异'), lines:content.split('\n')});
      }
    }
    if (row.role === 'assistant') {
      for (const match of content.matchAll(/^\x60{3}(?:diff|patch)\s*\n([\s\S]*?)^\x60{3}/gm)) {
        diffs.push({title:'回复中的差异', lines:match[1].trimEnd().split('\n')});
      }
    }
  }
  return {tools:tools.reverse(), diffs:diffs.reverse()};
}

// 兼容仅提供工作记录的桌面版本。按可见正文从末尾对齐两个独立的分页序列。
// 当前页起始于一串工具时，前一条正文可能位于工作记录的上一页。
function groupWork(body, rows) {
  const groups = new Map(), outputs = new Map();
  let i = body.length - 1;
  for (let j = rows.length - 1; j >= 0; j--) {
    const row = rows[j];
    if (row.role === 'tool' && row.tool_call_id) outputs.set(row.tool_call_id, row);
    if (row.role !== 'assistant' && row.role !== 'user') continue;
    const anchor = body[i];
    const visible = row.role === 'user' || row.content?.trim();
    if (visible && (!anchor || row.role !== anchor.role ||
        (row.role === 'assistant' && row.content !== anchor.content))) break;
    if (row.role === 'assistant' && row.tool_calls?.length) {
      const index = anchor?.index ?? -1;
      const tools = row.tool_calls.map((call, slot) => {
        const result = outputs.get(call.id);
        const tool = {index:row.index, slot, id:call.id, name:call.name, output:result?.index};
        localRecords.set(tool, {row, result});
        return tool;
      });
      groups.set(index, tools.concat(groups.get(index) || []));
    }
    if (visible) i--;
  }
  return groups;
}

const localRecords = new WeakMap();
let inlineWork = null;
function resetInlineWork() {
  inlineWork?.controller?.abort();
  inlineWork = null;
}

function syncInlineWork() {
  const work = inlineWork;
  if (!work || !sessionId || switching || document.hidden || !online) return;
  const last = messages.at(-1);
  const mark = [messageVersion, last?.index, last?.role, busy, runId].join(':');
  if (work.controller || (work.attempt === mark && Date.now() < work.next) || (work.mark === mark && !busy)) return;
  work.attempt = mark;
  const controller = work.controller = new AbortController();
  const body = messages;
  const params = new URLSearchParams({window_id:windowId, session_id:sessionId, view:'work'});
  api('/api/messages?' + params, undefined, '', controller).then(page => {
    if (work !== inlineWork || switching) return;
    work.groups = groupWork(body, page.messages);
    work.mark = mark;
    if (work.groups.size || $('messageRows').querySelector('.inline-tools')) renderMessages(messages, false);
  }).catch(() => {
    // 工作记录短时不可用不影响正文、流式回复和输入。
  }).finally(() => {
    work.controller = null;
    // Changed revisions still fetch immediately. A quiet in-flight tool gets a slow fallback.
    work.next = Date.now() + (messageVersion ? 15000 : 6000);
    if (work === inlineWork && work.mark === mark) syncInlineWork();
  });
}

// 正文只携带调用位置和名称。展开时读取对应工作记录，防止长输出拖慢每次刷新。
async function loadToolDetail(detail, tool) {
  const target = sessionId;
  const body = node('div', '正在读取…', 'tool-body');
  detail.append(body);
  async function read(index) {
    const params = new URLSearchParams({window_id:windowId, session_id:target, view:'work', before:index+1, limit:1});
    const page = await api('/api/messages?' + params);
    const row = page.messages.at(-1);
    if (row?.index !== index) throw new Error('工作记录已变化，请刷新会话');
    return row;
  }
  try {
    const cached = localRecords.get(tool);
    const [row, result] = cached ? [cached.row, cached.result] :
      await Promise.all([read(tool.index), tool.output == null ? null : read(tool.output)]);
    if (!detail.isConnected || target !== sessionId) return;
    const call = row.tool_calls?.[tool.slot];
    if (!call || call.id !== tool.id || call.name !== tool.name ||
        (result && (result.role !== 'tool' || result.tool_call_id !== tool.id))) {
      throw new Error('工作记录已变化，请刷新会话');
    }
    let input = call.arguments;
    if (input && !call.truncated) {
      try { input = JSON.stringify(JSON.parse(input), null, 2); } catch { /* 保留原始参数 */ }
    }
    body.replaceChildren();
    if (input) body.append(node('small','参数'), node('pre',input + (call.truncated ? '\n…参数已截断' : '')));
    body.append(node('small','输出'), node('pre',result ? result.content || '无文本输出' : '暂未收到输出'));
  } catch (error) {
    if (!detail.isConnected || target !== sessionId) return;
    const retry = node('button','重试');
    retry.onclick = () => { body.remove(); loadToolDetail(detail, tool); };
    body.replaceChildren(node('span',error.message), retry);
  }
}

function inlineTools(tools, old) {
  const group = node('details',null,'inline-tools');
  const summary = node('summary');
  const names = [...new Set(tools.map(t => t.name || '工具'))];
  const title = names.slice(0, 3).join('、') + (names.length > 3 ? ' 等' : '');
  const count = tools.length === 1 ? '工具调用' : tools.length + ' 次工具调用';
  summary.append(icon('terminal'),node('strong',count),node('span',title),icon('right'));
  group.append(summary);
  const expanded = new Set(Array.from(old?.querySelectorAll('details[open]') || [], el => el.dataset.key));
  const firstOpen = old?.open && old.querySelector(':scope > .tool-body') != null;
  group.ontoggle = () => {
    if (!group.open || group.childElementCount > 1) return;
    if (tools.length === 1) { loadToolDetail(group, tools[0]); return; }
    for (const tool of tools) {
      const item = node('details');
      item.dataset.key = JSON.stringify([tool.index, tool.slot, tool.id]);
      const heading = node('summary');
      heading.append(icon('right'),node('span',tool.name || '工具'));
      item.append(heading);
      item.ontoggle = () => {
        if (item.open && item.childElementCount === 1) loadToolDetail(item, tool);
      };
      group.append(item);
      item.open = expanded.has(item.dataset.key) || (firstOpen && tool === tools[0]);
    }
  };
  group.open = Boolean(old?.open);
  return group;
}

let workRows = [], workRevision = 0;
async function loadWork(older = false) {
  const request = ++workRevision;
  if (!older) workRows = [];
  const before = workRows[0]?.index;
  const target = sessionId;
  $('olderWork').hidden = true;
  $('workHint').textContent = '正在读取工作记录…';
  if (!older) $('workList').replaceChildren();
  try {
    const params = new URLSearchParams({window_id:windowId, session_id:target, view:'work'});
    if (before != null) params.set('before', before);
    const page = await api('/api/messages?' + params);
    if (target !== sessionId || request !== workRevision || !$('workSheet').open) return;
    workRows = [...page.messages, ...workRows];
    $('olderWork').hidden = !page.messages.length || !workRows[0]?.index;
    $('olderWork').textContent = '加载更早的记录';
    showWork($('diffWork').getAttribute('aria-pressed') === 'true', older);
  } catch (error) {
    if (request !== workRevision) return;
    $('workHint').textContent = error.message;
    $('olderWork').hidden = false;
    $('olderWork').textContent = '重试';
  }
}
function clearWork() {
  workRevision++;
  workRows = [];
  $('workList').replaceChildren();
}
function showWork(changes, preserve = false) {
  const list = $('workList');
  const scroll = list.scrollTop;
  const open = new Set([...list.children].flatMap((row,i) => row.open ? [i] : []));
  const items = collectWork(workRows);
  const target = sessionId;
  $('allWork').textContent = '工具输出 · ' + items.tools.length;
  $('diffWork').textContent = '差异片段 · ' + items.diffs.length;
  $('allWork').setAttribute('aria-pressed',String(!changes));
  $('diffWork').setAttribute('aria-pressed',String(changes));
  $('workHint').textContent = changes ? '仅含已加载消息中的片段。点选一行，将反馈加入草稿。' : '按最新调用排序，展开可查看参数和结果。';
  list.replaceChildren();
  const records = changes ? items.diffs : items.tools;
  for (const [index, item] of records.entries()) {
    const detail = node('details');
    const summary = node('summary');
    summary.append(icon(changes ? 'edit' : 'terminal'), node('span',item.title), icon('right'));
    detail.append(summary);
    detail.addEventListener('toggle', () => {
      if (!detail.open || detail.childElementCount > 1) return;
      if (!changes) {
        if (item.input) detail.append(node('small','参数'), node('pre',item.input));
        detail.append(node('small','输出'), node('pre',item.output === null ? '当前记录中还没有输出' : item.output || '无文本输出'));
        return;
      }
      const code = node('div',null,'diff-lines');
      let offset = 0;
      const more = node('button','显示更多行');
      function extend() {
        for (const line of item.lines.slice(offset,offset+160)) {
          const number = ++offset;
          const style = line.startsWith('+') && !line.startsWith('+++') ? 'plus' :
            line.startsWith('-') && !line.startsWith('---') ? 'minus' : '';
          const button = node('button', null, style);
          button.append(node('span', String(number)), document.createTextNode(line || ' '));
          button.onclick = () => {
            if (target !== sessionId || !target || switching) return;
            const input = $('input');
            const quote = line.length > 360 ? line.slice(0,360) + '…' : line;
            input.value += (input.value ? '\n' : '') + '关于「' + item.title + '」片段第 ' + number + ' 行\n> ' + quote + '\n';
            input.dispatchEvent(new Event('input'));
            $('workSheet').close();
            input.focus();
          };
          code.append(button);
        }
        more.hidden = offset >= item.lines.length;
      }
      more.onclick = extend;
      detail.append(code, more);
      extend();
    });
    if (preserve ? open.has(index) : changes && index === 0) detail.open = true;
    list.append(detail);
  }
  if (!records.length) list.append(node('p',changes ? '还没有可查看的差异片段' : '这段对话暂时没有工具记录','empty'));
  list.scrollTop = preserve ? scroll : 0;
}
