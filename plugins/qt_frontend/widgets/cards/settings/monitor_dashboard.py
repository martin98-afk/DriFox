"""运行监控的视图层。复用原有搜索、列表和操作，不重建数据连接。"""

from html import escape

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QTextEdit, QVBoxLayout

from ....utils.design_tokens import Colors, get_ui_font_size, set_style_sheet_if_changed
from .monitor_table import _tone


def install(view):
    if hasattr(view, '_metrics'):
        return
    layout = view.layout()
    layout.setContentsMargins(16, 10, 16, 10)
    layout.setSpacing(12)
    header = layout.itemAt(0).layout()
    close = header.itemAt(0).widget()
    close.setText('‹  返回')
    close.setObjectName('monitorBack')
    title = header.itemAt(2).widget()
    title.setText('运行监控')
    title.setObjectName('monitorHeading')
    header.itemAt(header.count() - 1).widget().setObjectName('monitorRefresh')
    view._issues.setObjectName('monitorFilter')
    view._open.setObjectName('monitorOpen')
    view._open.setText('查看插件详情  ›')
    view._position.setObjectName('monitorPosition')
    for button, label in ((view._previous, '上一页'), (view._next, '下一页')):
        button.setObjectName('monitorPage')
        button.setAccessibleName(label)
        button.setToolTip(label)
        button.setText('‹' if label == '上一页' else '›')
        button.setFixedWidth(34)
    view._metrics = QFrame(view)
    view._metrics.setObjectName('monitorStats')
    row = QHBoxLayout(view._metrics)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(0)
    view._numbers = []
    for index, label in enumerate(('插件总数', '需关注', '托管资源', '运行任务')):
        if index:
            divider = QFrame(view._metrics)
            divider.setObjectName('monitorRule')
            divider.setFixedSize(1, 32)
            row.addWidget(divider)
        cell = QVBoxLayout()
        cell.setContentsMargins(16, 8, 8, 8)
        cell.setSpacing(1)
        caption = QLabel(label, view._metrics)
        caption.setObjectName('monitorCaption')
        number = QLabel('—', view._metrics)
        number.setObjectName('monitorNumber')
        number.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        cell.addWidget(caption)
        cell.addWidget(number)
        row.addLayout(cell, 1)
        view._numbers.append(number)
    layout.insertWidget(layout.indexOf(view._summary), view._metrics)
    view._summary.hide()
    view._split = view._table.parentWidget()
    view._split.setHandleWidth(12)
    view._split.setStretchFactor(0, 1)
    view._split.setStretchFactor(1, 0)
    if not isinstance(view._detail, QTextEdit):
        previous = view._detail
        detail = QTextEdit()
        detail.setReadOnly(True)
        detail.setTabChangesFocus(True)
        detail.setAccessibleName(previous.accessibleName())
        view._split.replaceWidget(1, detail)
        previous.deleteLater()
        view._detail = detail
    view._detail.show()
    view._detail.setMinimumWidth(0)
    view._detail.setMinimumHeight(60)
    view._detail.setObjectName('monitorInspector')
    view._table.setObjectName('monitorList')
    view._table.setVerticalScrollMode(view._table.ScrollPerPixel)
    adapt(view, force=True)


def adapt(view, force=False):
    wide = view.width() >= max(730, get_ui_font_size() * 38)
    orientation = Qt.Horizontal if wide else Qt.Vertical
    if force or view._split.orientation() != orientation:
        view._split.setOrientation(orientation)
        if wide:
            side = max(246, min(380, int(view.width() * 0.32)))
            view._split.setSizes([view.width() - side - 44, side])
        else:
            view._split.setSizes([max(90, view.height() - 350), min(162, view.height() // 4)])
    failed = bool(view._summary.property('failed'))
    view._metrics.setVisible(not failed and view.height() >= 460)
    view._summary.setVisible(failed or view.height() < 460)


def summary(view, stats, active, queued):
    view._summary.setProperty('failed', False)
    view._summary.setVisible(view.height() < 460)
    view._metrics.setVisible(view.height() >= 460)
    view._metrics.setAccessibleName(view._summary.text())
    values = (stats['plugins'], stats['attention'], stats['resources'], active)
    for label, value in zip(view._numbers, values):
        label.setText(str(value))
    if queued:
        view._numbers[3].setText(f'{active}  /  排队 {queued}')
    view._numbers[3].setToolTip(f'运行 {active}，排队 {queued}')
    ink = _tone('alert' if stats['attention'] else 'ok').name()
    set_style_sheet_if_changed(view._numbers[1], f"color:{ink};")


def styles():
    size = get_ui_font_size()
    muted = _tone('muted').name()
    accent = _tone('accent').name()
    return f'''
        QLabel#monitorHeading {{font-weight:600; font-size:{size + 3}px;}}
        QFrame#monitorStats {{background:{_tone('header').name()};border:0;border-radius:12px;}}
        QFrame#monitorRule {{background:{Colors.DIVIDER_COLOR};border:0;}}
        QLabel#monitorCaption, QLabel#monitorPosition {{color:{muted};font-size:{max(12, size - 3)}px;}}
        QLabel#monitorNumber {{font-size:{size + 6}px;font-weight:600;}}
        #monitorBack, #monitorPage, #monitorRefresh, #monitorFilter, #monitorOpen {{
            border:0;background:transparent;border-radius:7px;padding:5px 9px;color:{Colors.TEXT_PRIMARY};}}
        #monitorBack:hover, #monitorPage:hover, #monitorRefresh:hover, #monitorFilter:hover {{background:{Colors.HOVER_BG};}}
        #monitorPage {{font-size:{size + 5}px;padding:0;}}
        #monitorPage:disabled, #monitorOpen:disabled {{color:{Colors.TEXT_SECONDARY};}}
        #monitorFilter:checked, #monitorOpen {{background:{_tone('selection').name()};color:{accent};}}
        #monitorOpen:hover {{background:{Colors.SELECTED_BG};}}
        #monitorList, #monitorInspector {{border:1px solid {Colors.DIVIDER_COLOR};border-radius:11px;}}
        #monitorInspector {{padding:10px;}}
    '''


def detail_html(report, text):
    size = get_ui_font_size()
    muted = _tone('muted').name()
    title = escape(report['title'])
    meta = 'v' + escape(str(report['version']))
    if report['name'] != report['title']:
        meta = escape(report['name']) + '  ·  ' + meta
    lines = text.splitlines()
    if not lines:
        return ''
    html = [f'<div style="font-size:{size + 2}px;font-weight:600">{title}</div>',
            f'<div style="color:{muted};font-size:{max(12, size - 3)}px">{meta}</div>']
    identity = lines[0].split('  ·  ')[-3:]
    html.append("<p>" + "<br>".join(escape(" · ".join(group)) for group in (identity[:-1], identity[-1:])) + "</p>")
    for line in lines[1:]:
        key, sep, body = line.partition('：')
        if not sep and ' [' in line:
            key, sep, body = line.partition(' ')
        if sep and len(key) <= 16:
            color = _tone('alert').name() if key.startswith(('异常', '等待', '绑定失败')) else muted
            html.append(f'<p><span style="color:{color};font-size:{max(12, size - 3)}px">{escape(key)}</span>'
                        f'<br>{escape(body)}</p>')
        else:
            html.append(f'<p>{escape(line)}</p>')
    return ''.join(html)
