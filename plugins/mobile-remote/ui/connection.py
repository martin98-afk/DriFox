"""连接区根据实际可用入口展示操作，避免把回环地址或固定口令放进二维码。"""

import io
import re

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QPixmap


def render_qr(page, payload):
    if payload != page._qr_key:
        page._qr_key = payload
        page._qr.clear()
        if payload:
            try:
                import segno

                qr = segno.make_qr(payload, error="m")
                buf = io.BytesIO()
                qr.save(buf, kind="png", scale=8, border=4)
                pix = QPixmap()
                if pix.loadFromData(buf.getvalue(), "PNG"):
                    pix.setDevicePixelRatio(pix.width() / 186)
                    page._qr.setPixmap(pix)
            except ImportError, ValueError, OSError:
                pass  # 仍提供复制地址和手动输入配对码。
    ready = bool(payload and page._qr.pixmap() and not page._qr.pixmap().isNull())
    page._qr.setVisible(ready)
    page._art.setVisible(not ready and page.viewport().width() >= 595)
    return ready


def render_connection(page, svc, running, opened, url, progress, devices):
    locked = page._mode == "locked"
    waiting = opened and not url
    working = page._applying
    lan = running and svc.host == "0.0.0.0"
    custom = page._fixed_url if running and page._connection_mode in (None, "custom") else ""
    using_lan = lan and not opened
    fixed = page._mode == "fixed" and not using_lan
    base = "" if waiting or working or locked else url or (page._local_url if using_lan else custom)
    page._address = base
    code, left = svc.auth.current_invite() if base and not fixed else ("", 0)
    payload = base if fixed else base + "#pair=" + code if code else ""
    qr = render_qr(page, payload)
    page._invite.setVisible(bool(code))
    page._code_label.setText(code[:3] + " " + code[3:] if code else "")
    page._expiry.setText(f"配对码 · {left // 60:02}:{left % 60:02} 后失效")
    page._copy_btn.setVisible(bool(base))
    page._copy_btn.setToolTip(base)
    page._new_code_btn.setVisible(bool(base and not fixed))
    page._new_code_btn.setText("换一个码" if code else "生成新二维码")
    choose = not (base or waiting or working or locked or using_lan)
    page._tunnel_btn.setVisible(choose)
    page._auto_btn.setVisible(using_lan and not (working or locked))
    page._auto_btn.setText("使用固定地址" if page._fixed_url else "一键远程（含公网）")
    page._auto_btn.setToolTip(
        "结束直连并使用固定 HTTPS 地址"
        if page._fixed_url
        else "结束 Wi-Fi 直连，优先使用专网，没有在线专网设备时会开启公网"
    )
    retry = bool(progress and not opened and page._last_route)
    page._tunnel_btn.setText("使用固定地址" if page._fixed_url else "重试连接" if retry else "一键连接")
    percent = re.search(r"(\d+)%$", progress) if waiting else None
    page._progress.setVisible(bool(percent))
    if percent:
        page._progress.setValue(int(percent.group(1)))
    retry_lan = using_lan and not base and page._lookup_failed
    page._lan_btn.setVisible(not (working or locked) and (not using_lan or retry_lan))
    if retry_lan:
        page._lan_btn.setText("重新查找")
        page._lan_btn.setToolTip("重新检测电脑的网络地址")
    else:
        page._lan_btn.setText("切换到同一 Wi-Fi" if opened or base else "同一 Wi-Fi 连接")
        page._lan_btn.setToolTip("结束当前共享并在可信 Wi-Fi 下连接" if opened else "在可信 Wi-Fi 下用一次性二维码配对")
    page._cancel.setVisible(waiting and not working)
    page._foot.setTextInteractionFlags(Qt.TextSelectableByMouse)

    route = "●  仅本机可用" if running else "●  远程连接未开启"
    title = "在其他设备上继续对话"
    detail = "手机扫码，或把链接复制到另一台电脑的浏览器中打开。"
    foot = "自动优先使用 Tailscale 专网，无在线专网设备时会开启公网。"
    if not page._has_tailscale:
        detail = "首次将下载 Tailscale，按系统提示安装并登录。随后手机扫码，或在电脑上打开链接。"
        foot = "优先专网，无在线专网设备时会开启公网。同一 Wi-Fi 免安装。"
    private = svc.tunnel.route == "serve"
    via = "Tailscale Serve · 专网" if private else "Tailscale Funnel · 公网"
    if svc.tunnel.automatic is True:
        via = "自动 · " + via
    if working:
        route, title, detail, foot = "●  正在处理", "正在应用设置", "请稍候，完成后会自动更新。", ""
    elif locked:
        title, detail, foot = "请重设安全码", "验证信息无法读取，请在下方「连接验证」中重设。", ""
    elif waiting:
        route = "●  正在选择线路" if svc.tunnel.route == "auto" else "●  " + via
        title = "正在准备连接" if not page._action_url else "在浏览器中完成授权"
        if page._action_url:
            route = "●  等待授权"
        detail, foot = progress or "正在连接 Tailscale…", "可随时取消，或切换到同一 Wi-Fi。"
        if page._action_url:
            foot = "浏览器没有打开？请点上方按钮。授权完成后会自动显示连接入口。"
        elif not page._has_tailscale and ("下载" in progress or "首次连接" in progress):
            title = "正在准备远程组件"
            foot = "只需准备一次。完成后将打开 Tailscale 登录页。"
    elif base:
        route = "●  " + (via if url else "使用固定地址" if base == custom else "Wi-Fi 直连已开启")
        title = "扫码或打开链接" if qr else "复制链接连接"
        detail = "在另一台设备上输入固定安全码。" if fixed else "手机扫码即可配对，电脑打开链接后输入下方配对码。"
        if not payload:
            title = "设备已配对" if devices else "邀请已失效"
            detail = "已配对的设备可继续访问。新设备请生成新二维码。" if devices else "生成新二维码和配对码即可连接。"
        elif not qr:
            detail = "在浏览器中打开链接，输入固定安全码。" if fixed else "在浏览器中打开链接，输入下方配对码。"
        if using_lan:
            detail = "请连接同一可信 Wi-Fi。" + detail
        elif url and private:
            detail = "仅限同一 Tailscale 专网中的设备。" + detail
        foot = base
        if url and progress:
            detail += " " + progress
    elif using_lan:
        route = "●  局域网"
        if retry_lan:
            title, detail, foot = "暂未找到局域网地址", "请检查电脑的 Wi-Fi 或网线连接，网络恢复后会自动重试。", ""
        else:
            title, detail, foot = "正在查找 Wi-Fi 地址", "正在检测电脑的网络连接。", ""
    elif page._fixed_url:
        detail, foot = "使用已配置的 HTTPS 入口，或切换到同一 Wi-Fi。", page._fixed_url
    if not opened and progress and not working:
        if not base:
            title = "连接还差一步"
            detail = progress
            foot = "可直接重试，或使用同一 Wi-Fi 免安装连接。"
        else:
            foot = progress
    page._route.setText(route)
    page._headline.setText(title)
    page._detail.setText(detail)
    page._foot.setText(foot)
    page._foot.setToolTip(foot)
    page._foot.setVisible(bool(foot))
    page._layout_actions()
