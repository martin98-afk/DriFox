# -*- coding: utf-8 -*-
"""qfluentwidgets RoundMenu 信号泄漏缺陷防御补丁。

上游缺陷（v1.x 未修）：``RoundMenu.removeAction`` 只把
``action.setProperty('item', None)``，**不断开** ``action.changed →
_onActionChanged`` 的连接。此后该 action 任何属性变化（setText / setIcon /
setEnabled / setVisible 等）都会进入槽，拿到 None 的 item 直接抛
AttributeError：

    File .../qfluentwidgets/components/widgets/menu.py, line 764,
    in _onActionChanged
        item.setIcon(self._createItemIcon(action))
    AttributeError: 'NoneType' object has no attribute 'setIcon'

实测触发于应用退出清理期（2026-11-14 01:27 crash log），偶发、无法溯源到
具体业务调用点（Qt C++ 层的 removeAction / 析构清理同样触发 changed，不经过
Python 覆写，业务侧拦不住）。

第二类崩溃：``self.sender()`` 拿到的是 PyQt 无法解析具体类型的 ``QObject``
wrapper（C++ 侧对象已析构、或发送者由 C++ 内部创建未在 PyQt 类型表注册），
它没有 ``changed`` 等 QAction 接口，进入槽后同样抛
``'QObject' object has no attribute 'changed'``（2026-11-29 运行期日志）。

修复：接管 ``RoundMenu._onActionChanged``：sender 非有效 QAction 时直接返回；
item 为 None 时断开本次连接后返回。SystemTrayMenu / CheckableMenu / EditMenu
等子类均未覆写该方法（已核对源码），patch 基类一处即覆盖全部菜单类型。
action 重新 add 回菜单时 ``addAction`` 会重新连接信号，断开不影响后续正常
使用（offscreen 实测）。

调用时机：任何菜单实例化之前即可（仅类属性赋值，不依赖 QApplication 实例），
由 main.py 在 import 段调用。幂等，重复调用无害。
"""

from PyQt5.QtCore import Qt
from loguru import logger


def patch_qfluentwidgets_menu() -> None:
    """给 RoundMenu._onActionChanged 补 None 防御（详见模块注释）"""
    from qfluentwidgets.components.widgets.menu import RoundMenu

    def _onActionChanged(self):
        """action changed slot（None 防御版，逻辑逐行对齐上游实现）"""
        action = self.sender()
        if action is None or not hasattr(action, 'changed'):
            # sender 不是有效 QAction：PyQt 解析不出具体类型的 QObject wrapper
            # 没有 changed / text / isEnabled 等接口。上游假定 sender 必为
            # QAction，实测抛 'QObject' object has no attribute 'changed'。
            # 此类对象已无 item 可刷新，直接放弃本帧。
            logger.debug(
                'RoundMenu._onActionChanged: sender 非有效 QAction，跳过 ({})',
                type(action).__name__ if action is not None else 'None',
            )
            return

        item = action.property('item')
        if item is None:
            # action 已移出菜单（上游 removeAction 只清 item 属性、不断信号）：
            # 断开本次连接防止后续每次属性变化都重复触发；action 再被 add 回
            # 菜单时 addAction 会重新连接。
            try:
                action.changed.disconnect(self._onActionChanged)
            except (TypeError, RuntimeError):
                pass
            return

        item.setIcon(self._createItemIcon(action))

        if action.text() != action.toolTip():
            item.setToolTip(action.toolTip())

        self._adjustItemText(item, action)

        if action.isEnabled():
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        else:
            item.setFlags(Qt.NoItemFlags)

        self.view.adjustSize()
        self.adjustSize()

    RoundMenu._onActionChanged = _onActionChanged


def patch_qfluentwidgets_icon_cache() -> None:
    """给 ``FluentIconBase.icon`` 加 (图标, 主题, 颜色) 缓存。

    上游实现每次调用都重走一遍：
        ``writeSvg(path, fill=color)``  —— QDomDocument 解析整个 SVG、改 path
        的 fill 属性、再序列化；然后 ``QIcon(SvgIconEngine(...))`` 新建引擎。

    主题切换时每个带颜色的图标都要重来一次。真实日志证据（bench_soak 加主题
    切换场景后抓到）：
        icon.py:196 writeSvg <- icon.py:274 icon <- stop_button.py:210 _draw_send_icon
        单次 52.6ms
    同一场景里 ``drawSvgIcon`` 另占 56.9ms × 2（新颜色首次渲染）。

    QIcon 是不可变值对象，按入参缓存后重复取用零成本。缓存键含 theme 与
    color，主题/配色变化自然换键，不会返回过期图标。上限 512 条：图标数
    × 主题档 × 常用色远低于该量级，超限整表清空（不引额外淘汰逻辑）。

    调用时机：任何图标实例化之前即可（仅类属性赋值）。幂等。
    """
    try:
        from qfluentwidgets.common.icon import FluentIconBase
    except Exception:  # noqa: BLE001 - 库结构变化时不装补丁
        return

    original = FluentIconBase.icon
    if getattr(original, "_drifox_cached", False):
        return  # 幂等

    cache: dict = {}
    cache_max = 512

    def _color_key(color):
        """把 color 入参归一成可哈希键。

        ⚠️ 不能用 ``str(color)``：PyQt 的 QColor 没有 __str__，``str()`` 返回
        ``<PyQt5.QtGui.QColor object at 0x...>`` —— 对象地址。两个不同颜色会
        因为地址不同而生成不同键（看似正常），但前一个 QColor 被回收后新对象
        可能复用同一地址 → 键冲突 → 返回错误颜色的图标（实测红/绿拿到同一个
        QIcon，像素完全相同）。用 ``rgba()`` 的整数值，稳定且可哈希。
        """
        if color is None:
            return None
        try:
            from PyQt5.QtGui import QColor

            if isinstance(color, QColor):
                return int(color.rgba())
            return int(QColor(color).rgba())
        except Exception:  # noqa: BLE001 - 非颜色入参退回字符串
            return str(color)

    def icon(self, theme=None, color=None):
        # Theme.AUTO / None 的 SVG 路径由 getIconColor → isDarkTheme() 动态决定
        # （深色取 :/icons 白图标，浅色取 :/icons_light 黑图标）。键里必须带上
        # 解析时的实际深浅，否则主题切换后仍返回旧主题解析出的 QIcon —— 实测
        # 胶囊图标在深色主题下隐形（tests/widgets/test_theme_refresh_mcp_and_
        # mention_icon.py::test_icon_pixmap_changes_with_theme 直接锁这条）。
        try:
            from qfluentwidgets.common.icon import Theme, isDarkTheme

            # 上游默认 theme=Theme.AUTO；补丁形参默认 None，必须在这里归一化，
            # 否则原样传 None 给路径解析会落进 getIconColor 的 else 分支恒取黑图标，
            # 且与 AUTO 共用同一个缓存键，把 qicon() 的深色白图标也污染成 #333。
            if theme is None:
                theme = Theme.AUTO
            if theme == Theme.AUTO:
                theme_key = ("auto", bool(isDarkTheme()))
            else:
                theme_key = theme
        except Exception:  # noqa: BLE001 - 取不到主题状态时退回原值
            theme_key = theme
        key = (self, theme_key, _color_key(color))
        hit = cache.get(key)
        if hit is not None:
            return hit
        result = original(self, theme, color)
        if len(cache) >= cache_max:
            cache.clear()
        cache[key] = result
        return result

    icon._drifox_cached = True  # type: ignore[attr-defined]
    FluentIconBase.icon = icon
    logger.debug("[qfluentwidgets-compat] 图标缓存补丁已安装")
