"""临时诊断：真实 Servo 下能力管理总览页的滚动/高度测量（用完删除）。"""

from pathlib import Path

from app.widgets.cards.settings.web_settings_page import _document
from app.widgets.servo_view import ServoView

ROOT = Path(__file__).resolve().parents[2] / "plugins" / "capability-manager" / "ui"

PRE = """
;(function(){
  const items = Array.from({length: 5}, (_, i) => ({label:'项目'+i, detail:'说明', id:'id'+i, source:'s', active: i%2===0}));
  const loading = {mode:'auto', ready:true, managed:true, managerAvailable:true, last:'2 分钟前'};
  window.__probeData = {
    tools:{items, unknown:0, loading},
    skills:{items, unknown:0},
    mcp:{items, unknown:0},
    hooks:{items, unknown:0},
    lsp:{items, unknown:0},
    agents:{items, unknown:0},
    values:{}
  };
  bridge = {
    detail: function(kind, arg, cb){ if(kind === 'page' && cb) cb(JSON.stringify(window.__probeData)); },
    invoke: function(){}, setValue: function(){}, reportHeight: function(){}
  };
})();
"""

POST = """
;(function(){
  state.sections = [{rows:[{type:'capabilities', tab:'overview'}]}];
  state.values = {};
  render();
})();
"""

MEASURE = """
(function(){
  const n = s => document.querySelector(s);
  const main = n('.ca-main'), wall = n('.ca-wall');
  const saved = wall.innerHTML;
  function reset(){ wall.innerHTML = saved; }
  function m(label){
    const t = wall.querySelector('.ca-tile');
    return [label, t ? t.scrollHeight : null, t ? t.clientHeight : null, wall.scrollHeight, main.scrollHeight];
  }
  const out = [];
  reset(); out.push(m('base'));
  const savedMain = main.innerHTML;
  main.innerHTML = '';
  const split = document.createElement('div'); split.className = 'ca-split ca-servers';
  const list = document.createElement('div'); list.className = 'ca-list'; list.style.height = '200px';
  for (let i = 0; i < 5; i++) {
    const row = document.createElement('div'); row.className = 'ca-line ca-server-head';
    row.innerHTML = '<div class="ca-grow"><strong>MCP 服务器 ' + i + '</strong><div class="ca-note">说明</div></div><span class="ca-arrow"></span>';
    list.appendChild(row);
  }
  split.appendChild(list); main.appendChild(split);
  out.push(['mcp list before', list.scrollHeight, list.clientHeight, list.firstChild.scrollHeight, list.firstChild.clientHeight]);
  list.querySelectorAll('.ca-server-head').forEach(r => { r.style.overflow = 'hidden'; });
  out.push(['mcp list after overflow hidden', list.scrollHeight, list.clientHeight, list.firstChild.scrollHeight, list.firstChild.clientHeight]);
  list.querySelectorAll('.ca-server-head').forEach(r => { r.style.overflow = ''; r.querySelector('.ca-arrow').style.transform = 'none'; });
  out.push(['mcp list arrow transform none', list.scrollHeight, list.clientHeight, list.firstChild.scrollHeight, list.firstChild.clientHeight]);
  main.innerHTML = savedMain;
  return JSON.stringify({rows: out, computed: (function(){ const t=wall.querySelector('.ca-tile'); const cs=getComputedStyle(t); return {display:cs.display, lineHeight:cs.lineHeight, height:cs.height, padding:cs.padding, fontSize:cs.fontSize, overflow:cs.overflow}; })()});
})()
"""


def test_cap_overview_layout(qapp, qtbot):
    html = _document(
        {"sections": []},
        extra_style=(ROOT / "view.css").read_text(encoding="utf8"),
        extra_script=PRE + (ROOT / "view.js").read_text(encoding="utf8") + POST,
        auto_connect=False,
    )
    view = ServoView(transparent=True)
    qtbot.addWidget(view)
    view.resize(900, 700)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=30000):
        view.setHtml(html)
    qtbot.wait(1200)
    out = {}
    view.runJavaScript(MEASURE, lambda v: out.__setitem__("v", v))
    qtbot.waitUntil(lambda: "v" in out, timeout=10000)
    print("\nPROBE:", out["v"])
