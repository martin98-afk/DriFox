"""独立设置页的布局。连接和验证入口常驻，设备与网络明细按需展开。"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QProgressBar,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


def label(text="", kind="hint", wrap=True):
    item = QLabel(text)
    item.setProperty("kind", kind)
    item.setTextFormat(Qt.PlainText)
    item.setWordWrap(wrap)
    if wrap:
        item.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return item


def button(text, callback, kind=""):
    item = QPushButton(text)
    item.setProperty("kind", kind)
    item.setCursor(Qt.PointingHandCursor)
    item.setAutoDefault(False)
    item.clicked.connect(callback)
    return item


def box(layout=QVBoxLayout, margin=0, spacing=8, name=""):
    widget = QFrame() if name else QWidget()
    widget.setObjectName(name)
    group = layout(widget)
    group.setContentsMargins(margin, margin, margin, margin)
    group.setSpacing(spacing)
    return widget, group


def rule(layout):
    line = QFrame()
    line.setObjectName("remoteRule")
    line.setFixedHeight(1)
    layout.addWidget(line)


def section(page, layout, glyph, title, hint, *actions):
    row, line = box(QHBoxLayout, spacing=12)
    line.setContentsMargins(0, 15, 0, 15)
    tile = label(kind="tile", wrap=False)
    tile.setFixedSize(38, 38)
    tile.setAlignment(Qt.AlignCenter)
    page._tiles.append((tile, glyph))
    line.addWidget(tile)
    copy, text = box(spacing=4)
    text.addWidget(label(title, "label"))
    text.addWidget(hint)
    content = QBoxLayout(QBoxLayout.LeftToRight)
    content.addWidget(copy, 1)
    if len(actions) == 1:
        content.addWidget(actions[0])
    else:
        controls = QHBoxLayout()
        controls.setSpacing(8)
        for action in actions:
            controls.addWidget(action)
        content.addLayout(controls)
    line.addLayout(content, 1)
    layout.addWidget(row)
    return tile, content


def build_page(page):
    page.setObjectName("mobileRemote")
    page.setWidgetResizable(True)
    page.setFrameShape(QFrame.NoFrame)
    page.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    page._tiles, page._icons = [], []
    content, outer = box(spacing=0, name="remoteContent")
    page.setWidget(content)
    content.setAutoFillBackground(False)
    page.viewport().setAutoFillBackground(False)
    body, main = box(spacing=16)
    main.setContentsMargins(6, 0, 6, 16)
    body.setMaximumWidth(960)
    outer.addWidget(body, 0, Qt.AlignHCenter)
    body.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    outer.addStretch(1)
    page._body = body
    header = QHBoxLayout()
    # 宿主在一级设置页顶端绘制页名，这里只呈现连接状态和操作。
    page._route = label(kind="route")
    header.addWidget(page._route, 1)
    page._end_btn = button("关闭公网", page._end_access, "link")
    header.addWidget(page._end_btn)
    page._switch = button("切换线路", page._options)
    page._switch.setLayoutDirection(Qt.RightToLeft)
    header.addWidget(page._switch)
    main.addLayout(header)
    _build_hero(page, main)
    page._status = label(kind="error")
    main.addWidget(page._status)
    page._stop_box, stop = box(QHBoxLayout)
    stop.addWidget(label("停止服务后不会随软件启动，设备下次需要重新配对。", "error"), 1)
    stop.addWidget(button("取消", page._stop_box.hide))
    page._stop_btn = button("停止并断开", page._stop_service, "danger")
    stop.addWidget(page._stop_btn)
    page._stop_box.hide()
    main.addWidget(page._stop_box)

    panel, rows = box(name="remotePanel", spacing=0)
    rows.setContentsMargins(18, 0, 18, 0)
    main.addWidget(panel)
    page._auto_start = QPushButton()
    page._auto_start.setCheckable(True)
    page._auto_start.setAutoDefault(False)
    page._auto_start.setCursor(Qt.PointingHandCursor)
    page._auto_start.setAccessibleName("启动时自动连接")
    page._auto_start.setToolTip("自动选择可能开启公网；停止服务会关闭自动连接。")
    page._auto_start.toggled.connect(page._toggle_auto_start)
    section(page, rows, "power", "启动时自动连接", label("随 DriFox 启动，恢复上次使用的线路"), page._auto_start)
    rule(rows)
    page._mode_label = label()
    page._security_btn = button("设置固定安全码", lambda: page._security())
    page._reset_btn = button("改用一次性码", lambda: page._security(reset=True))
    page._lock_tile, page._security_line = section(
        page, rows, "lock", "连接验证", page._mode_label, page._security_btn, page._reset_btn
    )
    rule(rows)
    page._devices_label = label()
    page._manage = button("管理  ▾", page._toggle_devices)
    page._phone_tile, _ = section(page, rows, "phone", "已配对设备", page._devices_label, page._manage)
    page._devices_box, devices = box(spacing=8)
    devices.setContentsMargins(0, 0, 0, 14)
    page._device_rows = QVBoxLayout()
    devices.addLayout(page._device_rows)
    revoke = QHBoxLayout()
    page._revoke_hint = label(kind="error")
    revoke.addWidget(page._revoke_hint, 1)
    page._revoke_btn = button("全部断开", page._on_revoke_all, "danger")
    page._confirm_revoke = button("确认断开", page._commit_revoke, "danger")
    revoke.addWidget(page._revoke_btn)
    revoke.addWidget(page._confirm_revoke)
    devices.addLayout(revoke)
    page._devices_box.hide()
    rows.addWidget(page._devices_box)
    rule(rows)
    page._folder_tile, _ = section(
        page,
        rows,
        "monitor",
        "文件共享",
        label("当前会话项目自动只读，收发箱可读写；可添加额外共享目录"),
        button("选择文件夹", page._toggle_shares),
    )
    page._shares, page._share_rows = box()
    page._shares.hide()
    rows.addWidget(page._shares)
    rule(rows)
    page._advanced_btn = button("展开  ▾", page._toggle_advanced)
    page._advanced_hint = label("端口、固定公网地址和刷新间隔")
    page._gear_tile, _ = section(page, rows, "adjust", "高级设置", page._advanced_hint, page._advanced_btn)
    _build_advanced(page, rows)


def _build_hero(page, main):
    hero, page._hero = box(QHBoxLayout, 24, 16, "remoteHero")
    main.addWidget(hero)
    info, text = box(spacing=9)
    page._hero.addWidget(info, 1)
    text.addStretch()
    page._headline = label(kind="headline")
    page._detail = label(kind="body")
    text.addWidget(page._headline)
    text.addWidget(page._detail)
    page._progress = QProgressBar()
    page._progress.setAccessibleName("组件下载进度")
    page._progress.setTextVisible(False)
    page._progress.setFixedHeight(5)
    page._progress.hide()
    text.addWidget(page._progress)
    page._invite, code = box(QHBoxLayout)
    page._code_label = label(kind="code", wrap=False)
    page._code_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    page._expiry = label()
    code.addWidget(page._code_label)
    code.addWidget(page._expiry, 1)
    text.addWidget(page._invite)
    text.addSpacing(4)
    page._actions = QBoxLayout(QBoxLayout.LeftToRight)
    page._actions.setSpacing(9)
    page._tunnel_btn = button("一键连接", lambda: page._connect("preferred"), "primary")
    page._lan_btn = button("同一 Wi-Fi 连接", page._on_lan)
    page._auto_btn = button("一键远程（含公网）", lambda: page._connect("preferred"))
    page._auto_btn.setMinimumHeight(40)
    page._lan_btn.setMinimumHeight(40)
    page._copy_btn = button("复制地址", page._on_copy, "primary")
    page._new_code_btn = button("换一个码", page._on_new_code)
    page._install = button("打开登录页  ↗", page._install_help, "primary")
    page._cancel = button("取消连接", page._close_tunnel)
    page._icons.extend(
        [
            (page._tunnel_btn, "globe", True),
            (page._lan_btn, "wifi", False),
            (page._auto_btn, "globe", False),
            (page._copy_btn, "copy", True),
            (page._new_code_btn, "refresh", False),
        ]
    )
    page._action_buttons = (
        page._install,
        page._tunnel_btn,
        page._copy_btn,
        page._new_code_btn,
        page._lan_btn,
        page._auto_btn,
        page._cancel,
    )
    for item in page._action_buttons:
        page._actions.addWidget(item)
    page._actions.addStretch(1)
    text.addLayout(page._actions)
    page._foot = label()
    text.addWidget(page._foot)
    text.addStretch()
    page._art = label(wrap=False)
    page._qr = label(kind="qr", wrap=False)
    page._qr.setFixedSize(192, 192)
    page._qr.setAlignment(Qt.AlignCenter)
    page._qr.setAccessibleName("远程连接二维码")
    for item in (page._art, page._qr):
        page._hero.addWidget(item, 0, Qt.AlignCenter)


def _build_advanced(page, rows):
    page._advanced, form = box(spacing=10)
    form.setContentsMargins(0, 0, 0, 16)
    page._port, page._poll = QSpinBox(), QSpinBox()
    page._port.setRange(1024, 65535)
    page._poll.setRange(100, 3000)
    page._poll.setSingleStep(50)
    page._poll.setSuffix(" ms")
    page._public_url = QLineEdit()
    page._public_url.setPlaceholderText("https://chat.example.com（可选）")
    for title, field in (("监听端口", page._port), ("流式刷新间隔", page._poll), ("固定公网地址", page._public_url)):
        row = QHBoxLayout()
        name = label(title, "body", False)
        name.setMinimumWidth(120)
        name.setBuddy(field)
        field.setAccessibleName(title)
        field.setMinimumWidth(0)
        field.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        row.addWidget(name)
        row.addWidget(field, 1)
        form.addLayout(row)
    form.addWidget(label("仅在已有 HTTPS 反向代理时填写固定地址。更改端口会重启服务并关闭当前共享。"))
    resources = QHBoxLayout()
    resources.addWidget(button("下载 Tailscale  ↗", page._tailscale, "link"))
    resources.addStretch()
    form.addLayout(resources)
    page._draft = label()
    form.addWidget(page._draft)
    actions = QHBoxLayout()
    actions.addStretch(1)
    page._discard = button("撤销编辑", page._discard_changes)
    page._save_btn = button("保存并应用", page._on_save, "primary")
    actions.addWidget(page._discard)
    actions.addWidget(page._save_btn)
    form.addLayout(actions)
    page._advanced.hide()
    rows.addWidget(page._advanced)
