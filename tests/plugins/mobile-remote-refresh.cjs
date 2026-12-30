// 用可控的异步回包验证浏览器刷新顺序，不依赖真实网络或计时。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function page() {
  const noop = () => {};
  const el = {open:true, value:'', dataset:{}, addEventListener:noop, querySelector:() => ({})};
  const requests = [];
  const ctx = vm.createContext({
    AbortController, setInterval:noop, setTimeout:noop, clearTimeout:noop,
    document:{documentElement:el, getElementById:() => el, querySelector:() => el, querySelectorAll:() => []},
    navigator:{}, window:el, matchMedia:() => el, setupPairing:() => ({show:noop})
  });
  vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
  const defer = controller => new Promise(resolve => requests.push({controller, resolve}));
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

Promise.all([conversation(), sidebar()]).catch(err => {
  console.error(err);
  process.exitCode = 1;
});
