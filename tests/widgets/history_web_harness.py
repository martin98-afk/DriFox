"""由 Qt 页面投影数据，QuickJS 运行插件完整脚本。替身只提供 DOM 和跨进程通道。"""

import json
from importlib import import_module

import pytest
import quickjs
from PyQt5.QtCore import QCoreApplication, QEvent

# 只实现挂载列表所用的浏览器接口。高度取实际占位元素，内容缩短时立即钳制 scrollTop。
_DOM = """
const window = globalThis, innerWidth = 320, Intl = {}, performance = {now:()=>0};
window.innerWidth = innerWidth;
function addEventListener() {}
function requestAnimationFrame() {return 1}
function cancelAnimationFrame() {}
function setTimeout() {return 1}
function clearTimeout() {}
function getComputedStyle() {return {fontSize:'14px', getPropertyValue:()=>''}}
const console = {error(message){throw Error(message)}};
class Element {
    children = []; dataset = {}; attrs = {}; classes = new Set();
    clientHeight = 480; parentNode = null; _text = ''; _top = 0;
    style = {setProperty(k,v){this[k]=v}, removeProperty(k){delete this[k]}};
    classList = {
        add:(...xs)=>xs.forEach(x=>this.classes.add(x)),
        remove:(...xs)=>xs.forEach(x=>this.classes.delete(x)),
        contains:x=>this.classes.has(x),
        toggle:(x,b=!this.classes.has(x))=>b ? this.classes.add(x) : this.classes.delete(x)
    };
    set className(value){this.classes = new Set(value.split(' '))}
    get className(){return [...this.classes].join(' ')}
    get firstElementChild(){return this.children[0]}
    get lastChild(){return this.children.at(-1)}
    get isConnected(){return !!this.parentNode}
    get scrollHeight(){return parseInt(this.querySelector('.spacer')?.style.height || '0')}
    get scrollTop(){return this._top}
    set scrollTop(value){this._top = Math.max(0, Math.min(value, this.scrollHeight-this.clientHeight))}
    get textContent(){return this._text + this.children.map(c=>c.textContent).join('')}
    set textContent(value){this._text=value;this.children=[];this.scrollTop=0}
    setAttribute(k,v){this.attrs[k]=String(v)}
    getAttribute(k){return this.attrs[k]}
    removeAttribute(k){delete this.attrs[k]}
    addEventListener(){}
    cloneNode(){return new Element()}
    matches(selector){
        return selector.split(/, */).some(part=>part.startsWith('.') && this.classes.has(part.slice(1)));
    }
    contains(node){return node===this || this.children.some(c=>c.contains(node))}
    remove(){
        if(this.parentNode) this.parentNode.children=this.parentNode.children.filter(c=>c!==this);
        this.parentNode=null;
    }
    insertBefore(child,before){
        if(typeof child==='string') child=Object.assign(new Element(),{textContent:child});
        child.remove();child.parentNode=this;
        this.children.splice(before ? this.children.indexOf(before) : this.children.length,0,child);
    }
    appendChild(child){this.insertBefore(child,null)}
    append(...items){items.forEach(x=>this.appendChild(x))}
    prepend(child){this.insertBefore(child,this.children[0])}
    replaceChild(child,previous){this.insertBefore(child,previous);previous.remove()}
    querySelectorAll(selector){
        const rows=[];
        for(const child of this.children){
            if(selector.startsWith('.') && child.classes.has(selector.slice(1))) rows.push(child);
            rows.push(...child.querySelectorAll(selector));
        }
        return rows;
    }
    querySelector(selector){return this.querySelectorAll(selector)[0]}
    getBoundingClientRect(){return {top:0,bottom:this.clientHeight,left:0,width:innerWidth,height:this.clientHeight}}
    click(){this.onclick({currentTarget:this,stopPropagation(){},preventDefault(){}})}
}
const document = {
    addEventListener,createElement:()=>new Element(),createElementNS:()=>new Element(),
    getElementById:()=>new Element(),documentElement:new Element()
};
"""


class HistoryView:
    def __init__(self, monkeypatch):
        self.web = web = import_module("plugins.history-manager.ui.history_web_page")
        self.records = []
        self.snapshot = {}
        self.api = {
            "session.history": {"list": lambda *args: self.records.copy(), "archived": self.records.copy},
            "window.current": self.snapshot.copy,
        }
        monkeypatch.setattr(web, "_api", self.api.get)
        monkeypatch.setattr(web, "_motion_enabled", lambda: False)
        monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {}))
        monkeypatch.setattr(web.HistoryPage, "_create_view", lambda self: None)
        monkeypatch.setattr(web.HistoryPage, "load", lambda self: None)
        self.page = web.HistoryPage()
        self.engine = quickjs.Context()
        self.engine.eval(_DOM)
        kit = import_module("plugins.history-manager.ui.webui.kit_js")
        self.engine.eval(kit.SCRIPT + "\n" + self.page._page_script())
        self.engine.eval("""
            const calls = [];
            bridge = {call(method, args){calls.push([method, JSON.parse(args)])}};
            const nodes = () => host.querySelectorAll('.list-item');
            const row = (kind,id) => nodes().find(n=>n._item.kind===kind && (id==null || n._item.id===id));
            const button = (n,title) => n.children.find(b=>b.title===title);
            const team = () => row('history')._parts.b;
        """)
        self.events = []
        self.page.emit = self.emit

    def js(self, script):
        value = self.engine.eval(script)
        return json.loads(value.json() or "null") if isinstance(value, quickjs.Object) else value

    def emit(self, event, payload=None):
        self.events.append(event)
        self.js(f"__drifoxEvents({json.dumps([[event, payload]])})")

    def refresh(self, rows, current=""):
        self.records[:] = rows
        self.snapshot["session_id"] = current
        self.page.refresh()

    def dispatch(self, script):
        """点击视图控件，原样转发其 RPC 名与参数，校验只发一次。"""
        self.js(script)
        [(method, args)] = self.js("calls.splice(0)")
        return getattr(self.page, "rpc_" + method)(**args)


@pytest.fixture
def history(qapp, monkeypatch):
    view = HistoryView(monkeypatch)
    try:
        yield view
    finally:
        # QuickJS 不进入 Qt 事件循环。让页面在绑定和能力替身仍存活时完成销毁，
        # 避免后面的原生 WebView 用例进入嵌套事件循环时触发延迟的 destroyed 槽。
        view.page.deleteLater()
        QCoreApplication.sendPostedEvents(view.page, QEvent.DeferredDelete)
        del view.page.emit
