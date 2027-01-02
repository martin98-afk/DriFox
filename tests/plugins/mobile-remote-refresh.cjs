// 用可控的异步回包验证浏览器刷新顺序，不依赖真实网络或计时。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function page() {
  const noop = () => {};
  const el = {open:true, value:'', dataset:{}, addEventListener:noop, querySelector:() => ({})};
  const requests = [];
  const ctx = vm.createContext({
    AbortController, queueMicrotask, setInterval:noop, setTimeout:noop, clearTimeout:noop,
    document:{documentElement:el, getElementById:() => el, querySelector:() => el, querySelectorAll:() => []},
    navigator:{}, window:el, matchMedia:() => el, setupPairing:() => ({show:noop})
  });
  vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
  const defer = controller => new Promise(resolve => requests.push({controller, resolve}));
  vm.runInContext('const realReadState = readState', ctx);
  ctx.readState = defer;
  ctx.api = (_path, _body, _version, controller) => defer(controller);
  ctx.drawSidebar = ctx.renderProjects = ctx.controls = noop;
  vm.runInContext("token = 'test'", ctx);
  return {ctx, requests};
}

async function conversation() {
  const {ctx, requests} = page();
  ctx.selectSession('A');
  const first = ctx.refresh();
  for (let i = 0; i < 10; ++i) ctx.handleEvent({type:'windows'});
  assert.equal(requests.length, 1);
  assert.equal(requests[0].controller.signal.aborted, false);
  requests[0].resolve();
  await first;
  assert.equal(requests.length, 2);
  ctx.selectSession('B');
  assert.equal(requests[1].controller.signal.aborted, true);
  assert.equal(requests.length, 3);
  assert.equal(requests[2].controller.signal.aborted, false);
}

async function sidebar() {
  const {ctx, requests} = page();
  let updates = 0;
  ctx.queueSidebar = () => updates++;
  const first = ctx.loadSidebar();
  for (let i = 0; i < 10; ++i) ctx.loadSidebar();
  assert.equal(requests.length, 1);
  requests[0].resolve({projects:[''], stamp:'one'});
  await first;
  assert.equal(vm.runInContext('library.stamp', ctx), 'one');
  assert.equal(updates, 1);

  const late = ctx.loadSidebar();
  ctx.resetTree();
  assert.equal(requests[1].controller.signal.aborted, true);
  requests[1].resolve({projects:[''], stamp:'old'});
  await late;
  assert.equal(vm.runInContext('library', ctx), null);
}

// 每轮只保留一个身份行。并行调用按 ID 对齐，工具正文不进入复制内容。
function toolGroups() {
  const {ctx} = page();
  const work = require('node:path').join(require('node:path').dirname(process.argv[2]), 'work.js');
  vm.runInContext(fs.readFileSync(work, 'utf8'), ctx);
  ctx.body = [
    {index:3, role:'user', content:'问题'},
    {index:4, role:'assistant', content:'检查中'},
    {index:5, role:'assistant', content:'结果'},
    {index:6, role:'user', content:'追问'},
    {index:7, role:'assistant', content:'下一轮'}
  ];
  const rows = [
    {...ctx.body[1], index:21, tool_calls:[{id:'a', name:'read'}, {id:'b', name:'shell'}]},
    {index:22, role:'tool', tool_call_id:'b', content:'B'},
    {index:23, role:'tool', tool_call_id:'a', content:'A'},
    {...ctx.body[2], index:24}, {...ctx.body[3], index:25},
    {index:26, role:'assistant', content:'', tool_calls:[{id:'c', name:'search'}]},
    {...ctx.body[4], index:27}
  ];
  ctx.groups = ctx.groupWork(ctx.body, rows);
  assert.deepEqual(Array.from(ctx.groups.get(4), t => t.output), [23, 22]);
  assert.equal(ctx.groups.get(6)[0].name, 'search');
  vm.runInContext('messages = body; inlineWork = {groups}', ctx);
  const visible = ctx.conversationRows(ctx.body);
  assert.equal(visible.map(m => m.role).join(), 'user,assistant,tools,assistant,user,tools,assistant');
  assert.deepEqual(Array.from(visible.filter(m => m.role === 'assistant'), m => m.continuation), [false,true,false]);
  assert.equal(ctx.replyText(4), '检查中\n\n结果');
  assert.equal(ctx.replyText(7), '下一轮');
  ctx.resetInlineWork();
  assert.equal(ctx.conversationRows(ctx.body)[1].content, '检查中\n\n结果');
}

// 生成文件下载只在回复正文提供。网页链接仍用普通锚点，代码块不改写。
function fileLinks() {
  const {ctx} = page();
  const script = require('node:path').join(require('node:path').dirname(process.argv[2]), 'files.js');
  const buttons = [], anchors = [];
  function element(tag) {
    const item = {append(){}, setAttribute(){}, classList:{add(){}}};
    if (tag === 'button') buttons.push(item);
    if (tag === 'a') anchors.push(item);
    return item;
  }
  ctx.document.createElement = element;
  ctx.document.createTextNode = text => text;
  ctx.icon = () => ({});
  vm.runInContext(fs.readFileSync(script, 'utf8'), ctx);
  ctx.appendReply(element('div'), [
    '[下载报表](/共享/统计%20(1).xlsx)', '路径：/共享/报告.pdf。',
    '[项目](https://example.test/guide.pdf)', '请打开 `output/note.md`',
    '结果：output/chart.png', '[拒绝](javascript:alert(1))',
    '```', '/共享/代码.txt'
  ].join('\n'));
  assert.deepEqual(buttons.filter(b => b.className === 'file-link').map(b => b.title), [
    '下载 /共享/统计 (1).xlsx','下载 /共享/报告.pdf','下载 output/note.md','下载 output/chart.png'
  ]);
  assert.equal(anchors[0].href,'https://example.test/guide.pdf');
}

fileLinks();
toolGroups();
async function newChatDraft() {
  const {ctx} = page();
  const realRead = vm.runInContext('realReadState', ctx);
  const calls = [];
  const elements = new Map();
  ctx.document.getElementById = id => {
    if (!elements.has(id)) elements.set(id, {value:'', hidden:true, firstElementChild:{}, querySelector:() => null, close(){}});
    return elements.get(id);
  };
  const noop = () => {};
  ctx.clearOutput = ctx.renderMessages = ctx.renderPending = ctx.fitInput = ctx.renderFiles = ctx.renderSessionStatus = ctx.refresh = noop;
  ctx.pairingStub = {forgetInvitation:noop};
  vm.runInContext('pairing.forgetInvitation = pairingStub.forgetInvitation', ctx);
  let reject = true;
  ctx.api = async (path, body) => {
    if (!body) return {snapshot:{session_id:'desktop', project:'甲'}, window_id:'w',
      windows:[{session_id:'desktop', desktop:true}], active_session_id:'desktop'};
    calls.push({path, body});
    if (reject) throw new Error('暂不可发送');
    return {session_id:'new'};
  };
  await realRead(new AbortController());
  assert.equal(ctx.document.getElementById('currentTitle').textContent, '新对话草稿');
  assert.equal(calls.length, 0);
  ctx.document.getElementById('projectSel').value = '乙';
  ctx.document.getElementById('projectSel').hidden = false;
  ctx.openNewDraft('乙');
  const input = ctx.document.getElementById('input');
  input.value = '首条消息';
  await realRead(new AbortController());
  assert.equal(calls.length, 0);
  await ctx.sendMessage(false);
  assert.equal(input.value, '首条消息');
  reject = false;
  await ctx.sendMessage(false);
  assert.deepEqual(JSON.parse(JSON.stringify(calls[1])), {
    path:'/api/send-new', body:{window_id:'w', session_id:'desktop', text:'首条消息', project:'乙'}
  });
  assert.equal(vm.runInContext('chosen', ctx), 'new');
  assert.equal(input.value, '');
}

Promise.all([conversation(), sidebar(), newChatDraft()]).catch(err => {
  console.error(err);
  process.exitCode = 1;
});
