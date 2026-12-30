"""将当前标签的 DOM、控制台和网络数据交给本地 Web 工具面板。"""

import re

from PyQt5 import sip
from PyQt5.QtCore import QTimer

_NETWORK_SCRIPT = r"""
(() => {
  if (window.__drifoxInspectorStop) window.__drifoxInspectorStop();
  const queue = {console:[], network:[]};
  window.__drifoxInspectorQueue = queue;
  const push = (list, value, limit) => {
    list.push(value);
    if (list.length > limit) list.splice(0, list.length - limit);
  };
  const format = value => {
    if (typeof value === "string") return value;
    try { return JSON.stringify(value) ?? String(value); }
    catch (_) { return String(value); }
  };
  const methods = ["log", "debug", "info", "warn", "error", "assert", "trace", "table"];
  const originals = {};
  for (const method of methods) {
    if (typeof console[method] !== "function") continue;
    originals[method] = console[method];
    console[method] = function(...args) {
      push(queue.console, "[" + method + "] " + args.map(format).join(" ").slice(0,8000), 500);
      return originals[method].apply(this, args);
    };
  }
  const emit = item => push(queue.network, item, 1000);
  const seenResources = new Set();
  const addResource = entry => {
    if (!entry || /^(fetch|xmlhttprequest)$/i.test(entry.initiatorType || "")) return;
    const key = String(entry.name) + "|" + String(entry.startTime);
    if (seenResources.has(key)) return;
    seenResources.add(key);
    emit({kind:entry.initiatorType || "resource", method:"GET", url:entry.name,
      duration:Math.round(entry.duration || 0), size:entry.transferSize || 0, status:entry.responseStatus || 0});
  };
  performance.getEntriesByType("resource").forEach(addResource);
  let observer = null;
  try {
    observer = new PerformanceObserver(list => list.getEntries().forEach(addResource));
    observer.observe({type:"resource", buffered:true});
  } catch (_) {}
  const originalFetch = window.fetch;
  if (typeof originalFetch === "function") {
    window.fetch = function(input, init) {
      const url = typeof input === "string" ? input : input && input.url || "";
      const method = String(init && init.method || input && input.method || "GET").toUpperCase();
      const started = performance.now();
      return originalFetch.apply(this, arguments).then(response => {
        emit({kind:"fetch", method, url:response.url || url, status:response.status,
          duration:Math.round(performance.now()-started), size:0});
        return response;
      }, error => {
        emit({kind:"fetch", method, url, status:0, duration:Math.round(performance.now()-started),
          error:String(error && error.message || error).slice(0,300)});
        throw error;
      });
    };
  }
  const xhrOpen = XMLHttpRequest.prototype.open;
  const xhrSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(method, url) {
    this.__drifoxRequest = {method:String(method || "GET").toUpperCase(), url:String(url || "")};
    return xhrOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function() {
    const xhr = this;
    const request = xhr.__drifoxRequest || {method:"GET", url:""};
    const started = performance.now();
    xhr.addEventListener("loadend", () => emit({kind:"xhr", method:request.method,
      url:xhr.responseURL || request.url, status:Number(xhr.status) || 0,
      duration:Math.round(performance.now()-started), size:0}), {once:true});
    return xhrSend.apply(this, arguments);
  };
  window.__drifoxInspectorStop = () => {
    if (observer) observer.disconnect();
    for (const [method, original] of Object.entries(originals)) console[method] = original;
    if (window.fetch !== originalFetch) window.fetch = originalFetch;
    if (XMLHttpRequest.prototype.open !== xhrOpen) XMLHttpRequest.prototype.open = xhrOpen;
    if (XMLHttpRequest.prototype.send !== xhrSend) XMLHttpRequest.prototype.send = xhrSend;
    delete window.__drifoxInspectorStop;
    delete window.__drifoxInspectorQueue;
  };
})();
"""


def _turnstile_hint(text):
    """仅解释 Cloudflare 公布的客户端错误码，网页日志不触发浏览器操作。"""
    match = re.fullmatch(r"\[Cloudflare Turnstile\] Error: ([0-9]{6})\.?", text.strip())
    if not match:
        return ""
    code = match[1]
    if code in {"110100", "110110", "400020", "400070"}:
        return "请联系网站管理员检查 Turnstile 站点密钥。"
    if code in {"110200", "400021"}:
        return "请联系网站管理员检查当前域名的 Turnstile 授权。"
    if code in {"110600", "110620"}:
        return "验证超时，请刷新页面后重试。"
    if code == "200100":
        return "请检查系统时间和网络缓存。"
    if code == "200500":
        return "验证框加载失败，请检查网络能否访问 challenges.cloudflare.com。"
    if code.startswith(("300", "600")):
        return "验证未通过，可从地址栏右侧用系统浏览器打开此页并重新验证。"
    return ""


class Inspector:
    def __init__(self, shell):
        self.shell = shell
        self.view = None
        self.sites = set()
        self._poll_pending = False
        self._poll_generation = 0
        self._timer = QTimer(shell)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._poll)

    def attach(self, view):
        if self.view is view:
            self.refresh()
            return
        self.detach()
        self.view = view
        view.diagnosticMessage.connect(self.diagnostic)
        view.attachInspector()
        self.shell.send("resetTools")
        self._timer.start()
        self.refresh()

    def detach(self):
        self._timer.stop()
        view, self.view = self.view, None
        self._poll_pending = False
        self._poll_generation += 1
        if view is not None and not sip.isdeleted(view):
            try:
                view.diagnosticMessage.disconnect(self.diagnostic)
                view.page().runJavaScript("window.__drifoxInspectorStop?.()")
                view.detachInspector()
            except TypeError, RuntimeError:
                pass
        self.sites.clear()

    def diagnostic(self, level, text):
        hint = _turnstile_hint(text) if level in {"Warn", "Error"} else ""
        line = f"[Servo · {level}] {text[:8000]}"
        self.shell.send("log", ["console", f"{line}  {hint}" if hint else line])

    def _poll(self):
        view = self.view
        if view is None or sip.isdeleted(view) or self._poll_pending:
            return
        self._poll_pending = True
        self._poll_generation += 1
        generation = self._poll_generation

        def reset_pending():
            if generation == self._poll_generation:
                self._poll_pending = False

        QTimer.singleShot(1500, reset_pending)

        def receive(events):
            if generation != self._poll_generation:
                return
            self._poll_pending = False
            if view is not self.view or sip.isdeleted(view) or not isinstance(events, dict):
                return
            for message in events.get("console", []):
                self.shell.send("log", ["console", str(message)[:8000]])
            for item in events.get("network", []):
                if isinstance(item, dict):
                    self._network_item(item)

        view.page().runJavaScript(
            """(() => {
                const queue = window.__drifoxInspectorQueue;
                if (!queue) return {console:[], network:[]};
                return {console:queue.console.splice(0), network:queue.network.splice(0)};
            })()""",
            receive,
        )

    def _network_item(self, item):
        url = str(item.get("url") or "")[:3000]
        if not url or url.startswith(("data:", "blob:")):
            return
        method = str(item.get("method") or "GET")[:12].upper()
        try:
            status = int(item.get("status") or 0)
            duration = max(0, int(item.get("duration") or 0))
            size = max(0, int(item.get("size") or 0))
        except TypeError, ValueError:
            return
        state = f"{status}" if status else "失败" if item.get("error") else "完成"
        detail = f"{method}  {state}  {url}  · {duration} ms"
        if size:
            detail += f" · {size} B"
        self.shell.send("log", ["network", detail[:8000]])

    def refresh(self, *_):
        view = self.view
        if view is None or sip.isdeleted(view):
            return
        self.shell.send("clearNetwork")
        self.shell.send("toolLoading", None)
        if not view.url().isEmpty():
            self._network_item({"kind": "document", "method": "PAGE", "url": view.url().toString(), "status": 0})
        view.page().runJavaScript(_NETWORK_SCRIPT)

        def source(html):
            if view is self.view and not sip.isdeleted(view):
                value = (html or "")[:500000]
                self.shell.send("source", value or "当前页面没有可显示的 DOM。")

        def sites(items):
            if view is self.view and not sip.isdeleted(view):
                self.sites = {item["name"] for item in items or []}
                self.shell.send("sites", items or [])

        view.page().toHtml(source)
        view.page().siteData(sites)

    def clear(self, site):
        if self.view is not None and site in self.sites:
            self.view.page().clearSiteData(site, self.refresh)
