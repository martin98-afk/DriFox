# -*- coding: utf-8 -*-
"""
余额显示组件 - 显示层

用量聚合（T6）：余额查询逻辑在 plugins/foundation/infra/usage_service.py 进程级单例，
本组件只负责显示——set_provider 仅更新显示状态，请求/缓存/轮询由
UsageService 统一驱动，结果经 balance_ready 信号广播回来。

服务商余额支持（url 白名单）由 providers 插件声明（ProviderDef.balance_fetcher），
本组件不再持有 BALANCE_APIS 硬编码表。
"""

from typing import Optional

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QWidget

from ..utils.design_tokens import scale_font_size
from ..utils.appearance import get_font_family_css
from .ui_helpers import _ThemedIconLabel


class BalanceDisplay(QWidget):
    """余额显示组件（显示层，请求委托 UsageService 全局单例）"""

    # 信号：当余额更新时发出
    balance_updated = pyqtSignal(float, str)  # balance, currency

    def __init__(self, parent=None):
        super().__init__(parent)
        self._balance = None
        self._currency = "¥"
        self._loading = False
        self._current_provider = ""
        self._current_config_id = ""  # 当前显示结果对应的 config_id（竞态校验）
        # ★ singleton 信号连接跟踪（销毁时统一断开，防泄漏）
        self._singleton_connections: list = []
        self.destroyed.connect(self._disconnect_singleton_connections)

        # 布局：图标 + 金额
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(4)
        layout.setAlignment(Qt.AlignVCenter)

        # 余额图标（主题感知 SVG，替代 emoji）
        self._icon_label = _ThemedIconLabel("余额", 14, self)

        # 金额标签
        self._balance_label = QLabel("", self)
        self._balance_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._balance_label.setStyleSheet(f"""
            QLabel {{
                color: #5aa9ff;
                {get_font_family_css()}
                font-size: {scale_font_size(12)}px;
                font-weight: 500;
                background: transparent;
                padding: 0px;
            }}
        """)

        layout.addWidget(self._icon_label)
        layout.addWidget(self._balance_label)

        # 初始隐藏
        self.setVisible(False)
        self.setFixedHeight(20)

        # ★ 用量聚合（T6）：余额结果由进程级单例 UsageService 广播
        # （缓存命中 / 后台抓取结果均经此信号），本组件只负责消费显示。
        # UsageService 只存 config 快照不持窗口引用；本连接随组件销毁自动断开。
        from ..dependencies import base_usage

        self._reg_sig(base_usage().balance_ready, self.show_balance_result)

        self.setToolTip("余额查询")

    # ── singleton 信号连接管理 ──────────────────────────
    def _reg_sig(self, signal, slot) -> None:
        """注册 singleton 信号连接，自动跟踪以便销毁时统一断开"""
        signal.connect(slot)
        self._singleton_connections.append((signal, slot))

    def _disconnect_singleton_connections(self) -> None:
        """断开所有 _singleton_connections 中的连接（destroyed 信号触发）"""
        for signal, slot in self._singleton_connections:
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self._singleton_connections.clear()

    def __del__(self) -> None:
        """析构兜底：再次清理 singleton 连接"""
        try:
            self._disconnect_singleton_connections()
        except Exception:
            pass

    def export_live_state(self):
        return (self._current_provider, self._current_config_id, self._loading,
                self._balance, self._currency, self.toolTip())

    def restore_live_state(self, state):
        # 只恢复显示，不能重发余额请求或向其他窗口重复广播。
        self._current_provider, self._current_config_id, self._loading, self._balance, self._currency, tip = state
        self._update_display(reveal=False)
        self.setToolTip(tip)
        return self.export_live_state() == state

    def retire_live(self):
        self._disconnect_singleton_connections()

    def _has_balance_support(self, provider_name: str) -> bool:
        """服务商是否支持余额查询（providers 插件声明 balance_fetcher）"""
        try:
            from ..dependencies import provider_registry

            return provider_registry.ProviderRegistry.get_instance().has_balance_support(provider_name)
        except Exception:
            return False

    def set_provider(self, provider_name: str, config_id: str = ""):
        """设置当前服务商（仅更新显示状态；请求由 UsageService 统一驱动）

        Args:
            provider_name: 真实服务商名（白名单判断）
            config_id: 当前配置 ID（UUID，用于结果竞态校验）
        """
        # 如果不是支持的服务商（providers 插件未声明余额 fetcher），隐藏组件
        if not self._has_balance_support(provider_name):
            self.setVisible(False)
            self._balance = None
            self._current_provider = ""
            self._current_config_id = ""
            return

        # 立即显示加载状态（具体余额结果由 balance_ready 广播带回）
        self._current_provider = provider_name
        self._current_config_id = config_id
        self._balance_label.setText("...")
        self.setVisible(True)

    def refresh(self):
        """手动刷新余额（对话完成后调用）— 请求由 UsageService 单例统一驱动

        仅恢复加载态显示；实际重新拉取由 main_widget._refresh_balance →
        UsageService.request_balance 触发（TTL 内命中缓存，过期重拉）。
        """
        if self._current_provider:
            self._balance_label.setText("...")

    def show_balance_result(self, provider_name: str, config_id: str, result):
        """UsageService 广播的余额结果（主线程执行）。

        过期结果（用户已切换服务商/配置）通过 config_id 校验直接忽略。
        """
        # 过期结果（用户已切换服务商）直接忽略
        if config_id != self._current_config_id:
            return
        self._loading = False

        if not result or result.get("hide"):
            self.setVisible(False)
            if result and result.get("tooltip"):
                self.setToolTip(result["tooltip"])
            return

        self._balance = result["balance"]
        self._currency = result["currency"]
        self._update_display()
        self.setToolTip(f"{result['provider']} 余额")
        self.balance_updated.emit(self._balance, self._currency)

    def _update_display(self, *, reveal=True):
        """更新显示"""
        if self._balance is None:
            self.setVisible(False)
            return

        balance = self._balance
        color = "#5aa9ff"  # 默认蓝色

        # 根据余额大小设置颜色
        if balance < 0:
            # 欠费或余额为负 - 红色
            color = "#ff6b6b"
        elif balance < 1:
            # 小余额 - 黄色警告
            color = "#f6c453"
        elif balance < 10:
            # 低于10元 - 橙色
            color = "#ff9f43"
        else:
            # 正常余额 - 蓝色
            color = "#5aa9ff"
        # 统一保留 1 位小数
        display_text = f"{self._currency}{balance:.1f}"

        self._balance_label.setStyleSheet(f"""
            QLabel {{
                color: {color};
                {get_font_family_css()}
                font-size: {scale_font_size(12)}px;
                font-weight: 500;
                background: transparent;
                padding: 0px;
            }}
        """)
        self._balance_label.setText(display_text)
        if reveal:
            self.setVisible(True)

    def clear(self):
        """清除显示"""
        self._balance = None
        self._balance_label.setText("")
        self._current_provider = ""
        self._current_config_id = ""
        self.setVisible(False)
        self.setToolTip("余额查询")
