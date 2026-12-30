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
