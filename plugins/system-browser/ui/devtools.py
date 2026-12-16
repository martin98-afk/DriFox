"""将当前标签的检查器数据交给本地 Web 工具面板。"""

from PyQt5 import sip


class Inspector:
    def __init__(self, shell):
        self.shell = shell
        self.view = None
        self.sites = set()

    def attach(self, view):
        if self.view is view:
            return
        self.detach()
        self.view = view
        view.diagnosticMessage.connect(self.diagnostic)
        view.attachInspector()
        self.shell.send("resetTools")
        self.refresh()

    def detach(self):
        if self.view is not None and not sip.isdeleted(self.view):
            self.view.diagnosticMessage.disconnect(self.diagnostic)
            self.view.detachInspector()
        self.view = None
        self.sites.clear()

    def diagnostic(self, level, text):
        self.shell.send("log", [level, text[:8000]])

    def refresh(self, *_):
        view = self.view
        if view is None:
            return

        def source(html):
            if view is self.view and not sip.isdeleted(view):
                self.shell.send("source", (html or "")[:500000])

        def sites(items):
            if view is self.view and not sip.isdeleted(view):
                self.sites = {item["name"] for item in items or []}
                self.shell.send("sites", items or [])

        view.page().toHtml(source)
        view.page().siteData(sites)

    def clear(self, site):
        if self.view is not None and site in self.sites:
            self.view.page().clearSiteData(site, self.refresh)
