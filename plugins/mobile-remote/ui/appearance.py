"""远程设置页的连接示意图、图标和明暗主题。"""

from PyQt5.QtCore import QByteArray, QSize, Qt
from PyQt5.QtGui import QIcon, QPainter, QPixmap
from PyQt5.QtSvg import QSvgRenderer

_GLYPHS = {
    "auto": '<path d="M3 7h3c5 0 7 10 12 10h3m-3-3 3 3-3 3M3 17h3c1.6 0 2.8-1 4-2.5m4-5C15.2 8 16.4 7 18 7h3m-3-3 3 3-3 3"/>',
    "monitor": '<rect x="2.5" y="4" width="19" height="13" rx="2.5"/><path d="M12 17v4m-5 0h10"/>',
    "check": '<path d="m5 12 4.5 4.5L19 7"/>',
    "power": '<path d="M12 2v10M6.5 5.5a9 9 0 1 0 11 0"/>',
    "link": '<path d="m9 15 6-6m-4-2 2-2a4.25 4.25 0 0 1 6 6l-2 2m-4 4-2 2a4.25 4.25 0 0 1-6-6l2-2"/>',
    "down": '<path d="m6 9 6 6 6-6"/>',
    "globe": '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>',
    "wifi": '<path d="M2 8q10-9 20 0M5.5 12q6.5-6 13 0M9 16q3-3 6 0M12 20v.2"/>',
    "lock": '<rect x="5" y="10" width="14" height="11" rx="3"/><path d="M8 10V7a4 4 0 0 1 8 0v3M12 14v3"/>',
    "phone": '<rect x="5.5" y="2" width="13" height="20" rx="3"/><path d="M10 18.5h4"/>',
    "adjust": '<path d="M3 7h5m5 0h8M3 17h9m5 0h4"/><circle cx="10.5" cy="7" r="2.5"/><circle cx="14.5" cy="17" r="2.5"/>',
    "copy": '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M5 16H4V5a2 2 0 0 1 2-2h9v2"/>',
    "refresh": '<path d="M20 11a8 8 0 1 0-2 6M20 4v7h-7"/>',
}


def svg(source, width, height):
    pix = QPixmap(width * 2, height * 2)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(QByteArray(source.encode())).render(painter)
    painter.end()
    pix.setDevicePixelRatio(2.0)
    return pix


def icon(name, color, size=18):
    return svg(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
        f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{_GLYPHS[name]}</svg>',
        size,
        size,
    )


def illustration(dark):
    # 空闲状态用电脑、手机与一条对话气泡提示连接方向。
    line, panel, cloud = ("#608dd4", "#192f4e", "#24486b") if dark else ("#739ae6", "#ffffff", "#d3e6ff")
    return svg(
        f"""
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 224 180">
      <circle cx="115" cy="88" r="85" fill="none" stroke="{line}" stroke-opacity=".22" stroke-dasharray="3 6"/>
      <circle cx="115" cy="88" r="72" fill="{cloud}" fill-opacity=".7"/>
      <path d="M17 64h-9m4-4v9m181-23h13m-6-6v13" stroke="{line}" stroke-width="2" stroke-linecap="round"/>
      <circle cx="48" cy="26" r="3.5" fill="#4dc8ac"/><circle cx="202" cy="138" r="3" fill="{line}"/>
      <rect x="32" y="49" width="137" height="91" rx="11" fill="{line}" opacity=".22"/>
      <rect x="28" y="43" width="139" height="90" rx="10" fill="{panel}" stroke="{line}" stroke-width="2.4"/>
      <path d="M28 62h139" stroke="{line}" opacity=".4"/>
      <g fill="{line}"><circle cx="40" cy="53" r="2"/><circle cx="48" cy="53" r="2"/><circle cx="56" cy="53" r="2"/></g>
      <path d="M21 133h153q-1 10-10 10H31q-9 0-10-10Z" fill="{panel}" stroke="{line}" stroke-width="2.4"/>
      <rect x="80" y="133" width="34" height="4" rx="2" fill="{line}"/>
      <rect x="44" y="77" width="62" height="15" rx="7" fill="{cloud}"/>
      <rect x="71" y="100" width="65" height="15" rx="7" fill="#4687f6"/>
      <path d="M82 107h34" stroke="white" stroke-width="3" stroke-linecap="round"/>
      <rect x="136" y="68" width="51" height="91" rx="11" fill="{panel}" stroke="#3475ec" stroke-width="3.5"/>
      <path d="M155 75h13m-11 77h9" stroke="#3475ec" stroke-width="3.5" stroke-linecap="round"/>
      <circle cx="161" cy="114" r="16" fill="#12ae91"/>
      <path d="M154 114l5 5 10-10" stroke="#fff" stroke-width="3" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M104 23h41a9 9 0 0 1 9 9v15a9 9 0 0 1-9 9h-24l-11 9v-9h-6a9 9 0 0 1-9-9V32a9 9 0 0 1 9-9Z" fill="#3272e6"/>
      <g fill="white"><circle cx="113" cy="40" r="3"/><circle cx="124" cy="40" r="3"/><circle cx="135" cy="40" r="3"/></g>
    </svg>""",
        224,
        180,
    )


def theme_colors(dark):
    return (
        ("#ecf2fc", "#a9bacf", "#202833", "#394758", "#91bbff", "#2b3f58", "#75869c", "#52dabb", "#ffa491")
        if dark
        else ("#192b47", "#596e89", "#ffffff", "#dce4ee", "#235fc8", "#e6f0ff", "#98a7ba", "#037963", "#bb3d37")
    )


def apply_theme(page, dark):
    ink, dim, panel, border, blue, hover, muted, good, danger = theme_colors(dark)
    page._switch.setIcon(QIcon(icon("down", dim, 14)))
    page._switch.setIconSize(QSize(14, 14))
    start, end = ("#1d2b42", "#15374b") if dark else ("#eff5ff", "#ddf5f7")
    page.setStyleSheet(f"""
        QScrollArea#mobileRemote, QWidget#remoteContent {{ border: 0; background: transparent; }}
        QWidget#remoteContent QProgressBar {{ border: none; background: {border}; border-radius: 2px; }}
        QWidget#remoteContent QProgressBar::chunk {{ background: {blue}; border-radius: 2px; }}
        QFrame#remotePanel, QFrame#remoteHero {{ border: 1px solid {border}; border-radius: 16px; background: {panel}; }}
        QFrame#remoteHero {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0.65, stop:0 {start}, stop:1 {end}); }}
        QFrame#remoteRule {{ background: {border}; border: none; }}
        QWidget#remoteContent QLabel {{ background: transparent; color: {ink}; border: none; font-size: 14px; }}
        QWidget#remoteContent QLabel[kind="headline"] {{ font-size: 25px; font-weight: 600; }}
        QWidget#remoteContent QLabel[kind="code"] {{ font-size: 22px; font-weight: 600; letter-spacing: 2px; }}
        QWidget#remoteContent QLabel[kind="label"] {{ font-size: 15px; font-weight: 600; }}
        QWidget#remoteContent QLabel[kind="hint"] {{ font-size: 13px; color: {dim}; }}
        QWidget#remoteContent QLabel[kind="route"] {{ color: {blue}; font-weight: 600; font-size: 13px; }}
        QWidget#remoteContent QLabel[kind="online"] {{ color: {good}; font-size: 13px; font-weight: 600; }}
        QWidget#remoteContent QLabel[kind="error"] {{ color: {danger}; font-size: 13px; }}
        QWidget#remoteContent QLabel[kind="tile"] {{ background: {hover}; border-radius: 11px; }}
        QWidget#remoteContent QLabel[kind="qr"] {{ background: white; border-radius: 12px; }}
        QWidget#remoteContent QPushButton {{
          padding: 0 13px; min-height: 33px; color: {ink}; border: 1px solid {border};
          border-radius: 9px; background: {panel}; font-size: 13px; font-weight: 500;
        }}
        QWidget#remoteContent QPushButton:hover {{ background: {hover}; border-color: {blue}; }}
        QWidget#remoteContent QPushButton[kind="primary"] {{ color: white; background: #2867dc; border-color: #2867dc; min-height: 38px; }}
        QWidget#remoteContent QPushButton[kind="primary"]:hover {{ background: #1b54c4; }}
        QWidget#remoteContent QPushButton[kind="link"] {{ background: transparent; color: {blue}; border-color: transparent; padding: 0 5px; }}
        QWidget#remoteContent QPushButton[kind="link"]:hover {{ background: {hover}; }}
        QWidget#remoteContent QPushButton[kind="danger"] {{ color: {danger}; }}
        QWidget#remoteContent QPushButton:focus {{ border: 1px solid {blue}; }}
        QWidget#remoteContent QPushButton:pressed {{ background: {border}; }}
        QWidget#remoteContent QPushButton:disabled {{ color: {muted}; background: transparent; border-color: {border}; }}
        QWidget#remoteContent QSpinBox, QWidget#remoteContent QLineEdit {{
          background: {panel}; color: {ink}; font-size: 14px; border-radius: 7px; padding: 4px 9px;
          min-height: 25px; border: 1px solid {border}; selection-background-color: #2867dc;
        }}
        QWidget#remoteContent QSpinBox:focus, QWidget#remoteContent QLineEdit:focus {{ border-color: {blue}; }}
    """)
    page._art.setPixmap(illustration(dark))
    for label, name in page._tiles:
        label.setPixmap(icon(name, blue, 20))
    for button, name, primary in page._icons:
        button.setIcon(QIcon(icon(name, "#ffffff" if primary else blue)))
        button.setIconSize(QSize(18, 18))
