"""从试用中的 Qt 控件和 Web 文档提取定位信息。标注不持有插件实例，也不采集表单值。"""

from __future__ import annotations

from dataclasses import dataclass
import json

from PyQt5 import sip
from PyQt5.QtCore import QPoint, QRect, QSize
from PyQt5.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QComboBox,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)


@dataclass(frozen=True)
class Target:
    name: str
    rect: QRect
    point: QPoint
    size: QSize
    path: tuple[str, ...] = ()
    selector: str = ""
    cell: tuple[int, int] | None = None

    def describe(self):
        x, y = self.point.x(), self.point.y()
        w, h = max(1, self.size.width()), max(1, self.size.height())
        locator = " > ".join(self.path)
        if self.selector:
            locator += " · 网页元素 " + self.selector
        return (
            f"{self.name} {locator}，范围 x,y,w,h={self.rect.getRect()}，"
            f"预览 {w}×{h}，距左 {x / w:.1%}，距顶 {y / h:.1%}"
        )

    def scaled(self, size):
        fx, fy = size.width() / max(1, self.size.width()), size.height() / max(1, self.size.height())
        x, y, w, h = self.rect.getRect()
        return QRect(round(x * fx), round(y * fy), max(1, round(w * fx)), max(1, round(h * fy)))


def _children(parent):
    counts = {}
    for child in parent.children():
        if isinstance(child, QWidget) and not child.isWindow():
            name = type(child).__name__
            if child.objectName():
                name += "#" + child.objectName()[:60]
            counts[name] = counts.get(name, 0) + 1
            yield f"{name}[{counts[name]}]", child


def _bounds(root, node, cell=None, *, rect=None):
    if cell and isinstance(node, QAbstractItemView):
        model = node.model()
        if model is None:
            return QRect()
        index = model.index(cell[0], cell[1], node.rootIndex())
        rect = node.visualRect(index)
        node = node.viewport()
    elif rect is None:
        rect = node.rect()
    while node is not root:
        if node is None or not node.isVisibleTo(root):
            return QRect()
        rect = rect.intersected(node.rect()).translated(node.pos())
        node = node.parentWidget()
    return rect.intersected(root.rect())


def _path(root, node):
    parts = []
    while node is not root:
        parent = node.parentWidget()
        parts.append(next(k for k, w in _children(parent) if w is node))
        node = parent
    return (type(root).__name__, *reversed(parts))


def node_at_path(root, path):
    if not path or type(root).__name__ != path[0]:
        return None
    node = root
    for part in path[1:]:
        node = next((w for key, w in _children(node) if key == part), None)
        if node is None:
            break
    return node


def resolve(root, target):
    """同一控件滚动、换版或窗口变宽时重新取边界，路径消失时不猜测新控件。"""
    node = node_at_path(root, target.path)
    return _bounds(root, node, target.cell) if node is not None else QRect()


def native_target(root, p):
    node = root.childAt(p) or root
    owner = node
    while owner is not root:
        if isinstance(owner, (QAbstractButton, QComboBox, QTextEdit, QPlainTextEdit)):
            node = owner
            break
        owner = owner.parentWidget()
    cell = None
    if isinstance(node, QAbstractButton):
        caption = " ".join(node.text().split())[:48]
        name = f"按钮 · {caption}" if caption else "按钮"
        if caption:
            same = [w for w in root.findChildren(QAbstractButton) if w.isVisibleTo(root) and w.text() == node.text()]
            if len(same) > 1 and node in same:
                name += f"  {same.index(node) + 1}/{len(same)}"
    elif isinstance(node, (QLineEdit, QTextEdit, QPlainTextEdit)):
        name = "输入框"
        if isinstance(node, QLineEdit) and node.echoMode() == QLineEdit.EchoMode.Normal:
            placeholder = " ".join(node.placeholderText().split())[:36]
            if placeholder:
                name += " · " + placeholder
    elif isinstance(node, QComboBox):
        name = "选择框"
    elif isinstance(node, QLabel):
        name = "标签"
    elif node is not root and isinstance(view := node.parentWidget(), QAbstractItemView) and node is view.viewport():
        index = view.indexAt(node.mapFrom(root, p))
        name = "列表"
        if index.isValid() and index.parent() == view.rootIndex():
            node = view
            cell = (index.row(), index.column())
            name = f"第 {cell[0] + 1} 行 · 第 {cell[1] + 1} 列"
    else:
        name = "容器" if node is not root else "预览区域"
    rect = _bounds(root, node, cell)
    return Target(name, rect, p, root.size(), _path(root, node), cell=cell)


# DOM 的 CSS 像素和 Qt 逻辑像素可能不同。双向传递归一化坐标，不读输入值或整段页面文本。
_PICK = r"""
(([x,y]) => {
  let n = document.elementFromPoint(x*innerWidth,y*innerHeight);
  if (!n) return null;
  n = n.closest('button,a,input,textarea,select,[role=button],[role=checkbox]') || n;
  const r=n.getBoundingClientRect(), tag=n.localName;
  const names = {button:'按钮',a:'链接',input:'输入框',textarea:'输入框',select:'选择框',
    img:'图片',canvas:'画布',svg:'图形',label:'标签',ul:'列表',ol:'列表',li:'列表项',
    table:'表格',tr:'表格行',td:'单元格',th:'表头',section:'内容区',header:'页头',footer:'页脚',
    nav:'导航',video:'视频',progress:'进度条',form:'表单',checkbox:'复选框',radio:'单选框',
    slider:'滑块',range:'滑块',tab:'标签页',switch:'开关',textbox:'输入框',searchbox:'搜索框',heading:'标题'};
  const role=n.getAttribute('role');
  const type=tag==='input' ? n.getAttribute('type') : '';
  let kind = names[role] || names[type] || names[tag] ||
    (/^h[1-6]$/.test(tag) ? '标题' : /^(strong|b|em|span|small|i|p|time|code|pre)$/.test(tag) ? '文本' : '容器');
  if (kind==='按钮' && tag!=='input' && !n.closest('[contenteditable]') &&
      !n.querySelector('input,textarea,select,[contenteditable]')) {
    const label=(n.getAttribute('aria-label')||n.getAttribute('title')||n.textContent||'')
      .trim().replace(/\s+/g,' ').slice(0,48);
    if (label) kind+=' · '+label;
  }
  const parts=[];
  for (let e=n; e; e=e.parentElement) {
    if (e.id && /^[a-zA-Z_][\w-]*$/.test(e.id) && document.querySelectorAll('#'+e.id).length===1) {
      parts.unshift(e.localName+'#'+e.id); break;
    }
    let i=1;
    for (let s=e.previousElementSibling;s;s=s.previousElementSibling) if (s.localName===e.localName) ++i;
    parts.unshift(e.localName+':nth-of-type('+i+')');
  }
  return [kind,parts.join(' > '),r.left/innerWidth,r.top/innerHeight,r.width/innerWidth,r.height/innerHeight];
})
"""
_RECTS = """(paths => paths.map(path => {
  const n=document.querySelector(path);
  if (!n) return null;
  const r=n.getBoundingClientRect();
  return [r.left/innerWidth,r.top/innerHeight,r.width/innerWidth,r.height/innerHeight];
}))"""


def _runner(node):
    # ServoView 直接执行脚本，Qt WebView 通过 page() 执行。普通 Qt 控件也可能有带参数的 page()。
    run = getattr(node, "runJavaScript", None)
    if callable(run):
        return run
    page = getattr(node, "page", None)
    if callable(page):
        try:
            run = getattr(page(), "runJavaScript", None)
            if callable(run):
                return run
        except RuntimeError, TypeError, AttributeError:
            pass
    return None


def web_view(root, point):
    """只沿鼠标实际命中的控件向上查找，避免选中其它网页或被 Qt 控件遮住的内容。"""
    node = root.childAt(point) or root
    while node is not None:
        if _runner(node) is not None:
            return node
        if node is root:
            break
        node = node.parentWidget()
    return None


def _web_rect(web, root, values):
    try:
        x, y, w, h = values
        rect = QRect(round(web.width() * x), round(web.height() * y), round(web.width() * w), round(web.height() * h))
        return _bounds(root, web, rect=rect)
    except ValueError, TypeError, OverflowError:
        return QRect()


def pick(root, p, callback):
    web = web_view(root, p)
    if web is None:
        callback(native_target(root, p))
        return
    local = web.mapFrom(root, p) if web is not root else p
    path = _path(root, web)
    xy = [local.x() / max(1, web.width()), local.y() / max(1, web.height())]

    def found(result):
        if sip.isdeleted(web) or sip.isdeleted(root) or node_at_path(root, path) is not web:
            return
        if isinstance(result, list) and len(result) == 6 and all(isinstance(s, str) for s in result[:2]):
            rect = _web_rect(web, root, result[2:])
            if rect.isValid() and result[1]:
                callback(Target(result[0][:70], rect, p, root.size(), path, selector=result[1]))
                return
        callback(Target("位置", QRect(p, p), p, root.size()))

    try:
        run = _runner(web)
        if run is None:
            found(None)
            return
        run(_PICK + "(" + json.dumps(xy) + ")", found)
    except RuntimeError, AttributeError, TypeError:
        found(None)


def web_bounds(root, web, selectors, callback):
    def found(results):
        if sip.isdeleted(root):
            return
        if isinstance(results, list) and len(results) == len(selectors) and web is not None and not sip.isdeleted(web):
            callback([_web_rect(web, root, r) for r in results])
        else:
            callback([QRect() for _ in selectors])

    run = _runner(web) if web is not None and web.isVisibleTo(root) else None
    if run is None:
        found(None)
        return
    try:
        run(_RECTS + "(" + json.dumps(selectors) + ")", found)
    except RuntimeError, AttributeError, TypeError:
        found(None)
