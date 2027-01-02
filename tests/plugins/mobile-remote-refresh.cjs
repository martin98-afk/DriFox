// 用可控的异步回包验证浏览器刷新顺序，不依赖真实网络或计时。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function page() {
  const noop = () => {};
  const el = {open:true, value:'', dataset:{}, addEventListener:noop, querySelector:() => ({})};
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, {...el, dataset:{}});
    return elements.get(id);
  };
  const requests = [];
  const ctx = vm.createContext({
    AbortController, queueMicrotask, setInterval:noop, setTimeout:noop, clearTimeout:noop,
    document:{documentElement:el, getElementById:element, querySelector:() => el, querySelectorAll:() => []},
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

function richStreaming() {
  const {ctx}=page();
  function element(tag, text='') {
    const e={tag,text,children:[],attrs:{},className:'',parent:null,
      append(...nodes){for(const child of nodes){child.parent=this;this.children.push(child);}},
      remove(){if(this.parent){const i=this.parent.children.indexOf(this);if(i>=0)this.parent.children.splice(i,1);this.parent=null}},
      replaceChildren(){for(const child of this.children)child.parent=null;this.children=[];this.text=''},
      setAttribute(k,v){this.attrs[k]=v}
    };
    e.classList={add(c){e.className+=' '+c}};
    Object.defineProperty(e,'textContent',{get(){return e.text+e.children.map(c=>c.textContent).join('')},set(v){e.text=String(v);e.children=[]}});
    return e;
  }
  ctx.document.createElement=element;
  ctx.document.createTextNode=text=>element('#text',text);
  const serialize=e=>[e.tag,e.className,e.text,e.attrs,e.href||'',e.children.map(serialize)];
  const fence=String.fromCharCode(96).repeat(3);
  const text=['# 诊断报告','| 测点 | 状态 |','| --- | :---: |','| 温度 | **正常** |','| 压力 | 25 |',
    '1. 第一步','  - [x] 已确认','> 信息','---','*斜体* ~~旧结论~~',
    fence+'python','x = "<script>"','print(x)',fence,'[链接](https://example.test/x)','<script>alert(1)</script>'].join('\n');
  const streamed=element('div');
  let state={};
  for(let i=1;i<=text.length;i+=3){
    const part=text.slice(0,i);
    state=ctx.updateStreamingReply(streamed,part,state);
    const full=element('div');ctx.appendReply(full,part);
    assert.deepEqual(serialize(streamed),serialize(full),'prefix '+i);
  }
  state=ctx.updateStreamingReply(streamed,text,state);
  const full=element('div');ctx.appendReply(full,text);
  assert.deepEqual(serialize(streamed),serialize(full));
  const tags=[];function walk(e){tags.push(e.tag);e.children.forEach(walk);}walk(full);
  assert(tags.includes('h1')&&tags.includes('table')&&tags.includes('th')&&tags.includes('td')&&tags.includes('pre')&&tags.includes('del'));
  assert(!tags.includes('script'));
  const rewritten='## 修订\n| A | B |\n| --- | --- |\n| 一 | 二 |';
  state=ctx.updateStreamingReply(streamed,rewritten,state);
  const revised=element('div');ctx.appendReply(revised,rewritten);
  assert.deepEqual(serialize(streamed),serialize(revised));
}
async function liveTransport() {
  const {ctx}=page();
  ctx.TextDecoder=TextDecoder;ctx.URLSearchParams=URLSearchParams;
  const encoder=new TextEncoder();
  const first={ok:true,cursor:'x',offset:2,text:'你好',append:false,pending_chars:0,running:true};
  const second={ok:true,cursor:'x',offset:3,text:'🎉',append:true,pending_chars:0,running:true};
  const end={ok:true,cursor:'y',offset:0,text:'',append:false,pending_chars:0,running:false};
  const bytes=encoder.encode([first,second,end].map(x=>'data: '+JSON.stringify(x)+'\n\n').join(''));
  let frames=[bytes.slice(0,17),bytes.slice(17,42),bytes.slice(42)], seen=[];
  ctx.fetch=async()=>({ok:true,headers:{get:()=> 'text/event-stream'},body:{getReader:()=>({read:async()=>({done:!frames.length,value:frames.shift()})})}});
  ctx.applyPart=(current,part)=>{seen.push(part.text);current.position={cursor:part.cursor,offset:part.offset};current.text+=part.text};
  ctx.refresh=()=>{};
  const current={sid:'a',position:{cursor:'',offset:0},pendingChars:0,controller:new AbortController(),text:''};
  assert.equal(await ctx.followLiveStream(current,()=>true),true);
  assert.deepEqual(seen,['你好','🎉']);
  assert.equal(current.text,'你好🎉');
  assert(current.controller.signal.aborted);
  ctx.fetch=async()=>({ok:true,headers:{get:()=> 'application/json'},body:{}});
  current.controller=new AbortController();
  assert.equal(await ctx.followLiveStream(current,()=>true),false);
  assert(current.controller.signal.aborted);
}
function previewCacheBounds(){
  const {ctx}=page();
  const rows=Array.from({length:25},(_,i)=>({index:i,role:'assistant',content:'x'.repeat(4800),secret:'do not cache'}));
  for(let i=0;i<6;i++)ctx.rememberPreview('s'+i,'title',rows);
  assert.equal(vm.runInContext('conversationPreview.size',ctx),4);
  assert.equal(vm.runInContext('conversationPreview.has("s0")',ctx),false);
  const saved=vm.runInContext('conversationPreview.get("s5").rows',ctx);
  assert(saved.length<=20);
  assert(saved.every(x=>!('secret' in x)));
}
fileLinks();
toolGroups();
async function newChatDraft() {
  const {ctx} = page();
  const realRead = vm.runInContext('realReadState', ctx);
  const applyModel = ctx.document.getElementById('modelApply').onclick;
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
  // 选择草稿模型仅落本地；不能调用 /api/model 或修改来源会话。
  vm.runInContext("modelTarget = {window_id:'w',session_id:'desktop',draft:newDraft,provider:'p2',name:'m2',providers:[{id:'p2',models:['m2']}]} ", ctx);
  await applyModel();
  assert.equal(vm.runInContext('newDraft.model', ctx), 'm2');
  await realRead(new AbortController());
  assert.equal(calls.length, 0);
  await ctx.sendMessage(false);
  assert.equal(input.value, '首条消息');
  reject = false;
  await ctx.sendMessage(false);
  assert.deepEqual(JSON.parse(JSON.stringify(calls[1])), {
    path:'/api/send-new', body:{window_id:'w', session_id:'desktop', text:'首条消息', project:'乙', provider:'p2', model:'m2'}
  });
  assert.equal(vm.runInContext('chosen', ctx), 'new');
  assert.equal(input.value, '');
}

function userMessageActions() {
  const {ctx} = page();
  const input = {value:'', disabled:false, focus(){}};
  const composer = {hidden:false};
  const elements = new Map([['input', input], ['composer', composer]]);
  ctx.document.getElementById = id => elements.get(id) || {hidden:false};
  ctx.fitInput = ctx.controls = ctx.notify = () => {};
  ctx.row = {role:'user', index:2, content:'原始问题'};
  vm.runInContext("sessionId = 'S'; messages = [row]", ctx);
  ctx.editUserDraft(ctx.row);
  assert.equal(input.value, '原始问题');
  assert.equal(vm.runInContext("drafts.get('S')", ctx), '原始问题');
  input.value = '未发送草稿';
  ctx.editUserDraft(ctx.row);
  assert.equal(input.value, '未发送草稿');
  input.value = '';
  vm.runInContext("previewActive = true", ctx);
  ctx.editUserDraft(ctx.row);
  assert.equal(input.value, '');
  vm.runInContext("previewActive = false; messages = []", ctx);
  ctx.editUserDraft(ctx.row);
  assert.equal(input.value, '');
}
async function userMessageMutation() {
  const {ctx} = page();
  const elements = new Map(), calls = [];
  ctx.document.getElementById = id => {
    if (!elements.has(id)) elements.set(id,{value:'', hidden:false});
    return elements.get(id);
  };
  ctx.fitInput = ctx.controls = ctx.notify = ctx.refresh = () => {};
  ctx.row = {role:'user', index:0, content:'旧问题'};
  vm.runInContext("sessionId = 'S'; windowId = 'W'; messages = [row]; messageVersion = 'E:1'; online = true", ctx);
  let confirm = false;
  ctx.window.confirm = () => confirm;
  ctx.api = async (path, body) => {
    calls.push({path,body});
    return {ok:true,draft:'旧问题'};
  };
  await ctx.mutateUserRound(ctx.row,'undo');
  assert.equal(calls.length, 0);
  confirm = true;
  vm.runInContext('busy = true',ctx);
  await ctx.mutateUserRound(ctx.row,'undo');
  assert.equal(calls.length, 0);
  vm.runInContext('busy = false',ctx);
  ctx.document.getElementById('input').value = '未发送草稿';
  await ctx.mutateUserRound(ctx.row,'undo');
  assert.equal(calls.length, 0);
  ctx.document.getElementById('input').value = '';
  await ctx.mutateUserRound(ctx.row,'undo');
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0])), {path:'/api/message/action',
    body:{window_id:'W',session_id:'S',action:'undo',index:0,message_version:'E:1'}});
  assert.equal(ctx.document.getElementById('input').value, '旧问题');
  assert.equal(vm.runInContext('messageVersion',ctx), '');
}

userMessageActions();

richStreaming();
previewCacheBounds();
Promise.all([conversation(), sidebar(), newChatDraft(), liveTransport(), userMessageMutation()]).catch(err => {
  console.error(err);
  process.exitCode = 1;
});
