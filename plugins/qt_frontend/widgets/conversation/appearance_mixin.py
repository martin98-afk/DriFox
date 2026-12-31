"""应用界面配置，批量刷新主题、字体和浮动卡片。"""

from __future__ import annotations

import copy

from loguru import logger

from ... import window_registry
from ...dependencies import constants
from ...qt.controls import setFont
from ...utils.appearance import get_font_family_css
from ...utils.design_tokens import (
    Colors,
    apply_font_size_to_widget,
    font_size_css,
    scale_font_size,
    scale_icon_size,
    set_style_sheet_if_changed,
)
from ...utils.theme_manager import theme_manager
from ..cards.settings.base_settings_card import BaseSettingsCard
from ..message_card import MessageCard
from .session_support import _bottom_notice
from .window_host import ConversationHost


class ConversationAppearanceMixin(ConversationHost):
    @staticmethod
    def _sync_context_declaration(existing: dict, model_fields: dict) -> None:
        """同步参数页的上下文长度和已有的高优先级声明，未声明的模型保持自动。"""
        # 网页回传数字字符串，底部卡片回传整数及隐藏的旧「上下文长度」。
        value = model_fields.get("最大Token", model_fields.get("上下文长度"))
        try:
            limit = int(value)
        except TypeError, ValueError:
            return
        if limit <= 0:
            return
        existing["最大Token"] = existing["上下文长度"] = limit
        if existing.get("声明_上下文长度") not in (None, ""):
            existing["声明_上下文长度"] = limit

    def _on_config_applied(self, new_config: dict):
        if getattr(self, "_is_destroyed", False):
            return
        current_name = self._current_provider_name
        if not current_name:
            return
        if not new_config:
            return

        # 区分模型级与连接级字段
        model_keys = constants.MODEL_LEVEL_KEYS
        model_fields = {}
        conn_fields = {}
        current_model_name = new_config.get("模型名称", self._current_model_name or "")

        for key, value in new_config.items():
            if key in model_keys:
                model_fields[key] = value
            else:
                conn_fields[key] = value

        # 注意：必须用 deepcopy！ConfigItem.value 返回内部 dict 引用
        saved_providers = copy.deepcopy(self.cfg.llm_saved_providers.value) or {}
        model_overrides = copy.deepcopy(self.cfg.llm_model_overrides.value) or {}

        old_config = saved_providers.get(current_name, self._valid_configs.get(current_name, {}))

        # 1. 连接级字段 → 写入 saved_providers[config_id]
        if conn_fields:
            old_config.update(conn_fields)
            self._valid_configs[current_name] = old_config
            saved_providers[current_name] = old_config
            self.cfg.set(self.cfg.llm_saved_providers, saved_providers, save=True)
            logger.debug(
                f"[_on_config_applied] 连接级字段 -> saved_providers[{current_name}]: {list(conn_fields.keys())}"
            )

        # 2. 模型级字段 → 写入 model_overrides[服务商名||模型名]
        if model_fields and current_model_name:
            provider_name = self._valid_configs.get(current_name, {}).get("provider_name", current_name)
            override_key = f"{provider_name}||{current_model_name}"
            existing = model_overrides.get(override_key, {}).copy()
            existing.update(model_fields)
            # 写在 update 之后：底部卡片会把 hide_in_card 的 声明_上下文长度 原样回传，
            # 放在 update 之前会被旧声明值盖回去。
            self._sync_context_declaration(existing, model_fields)
            model_overrides[override_key] = existing
            self.cfg.set(self.cfg.llm_model_overrides, model_overrides, save=True)
            logger.debug(
                f"[_on_config_applied] 模型级字段 -> model_overrides[{override_key}]: {list(model_fields.keys())}"
            )

        self._load_model_configs()
        logger.debug(f"[_on_config_applied] saved: conn={list(conn_fields.keys())}, model={list(model_fields.keys())}")

        # 思考等级可能已变更 → 刷新参数配置按钮上的思考强度显示
        self._update_settings_effort_btn()

        # ★ 用量聚合（T6）：配置字段（API_KEY/cookie 等）变更后失效用量/余额缓存，
        # 下次请求强制重拉（幂等，可重复调用）。
        try:
            from ...dependencies import base_usage

            base_usage().invalidate(current_name)
        except Exception:
            pass
        # 🐛 invalidate 会移除该 config 的 active key + 快照，若此处不重新请求，
        # 单例 60s 轮询 timer 将因集合为空而死亡，圆环/余额永久停更
        # （直到用户切换模型触发 _update_model_selector_btn 才恢复）。
        # _update_balance_display 内部：request_balance + _refresh_coding_plan
        # → 重新注册 active key 并立即重拉新配置的用量。
        try:
            self._update_balance_display()
        except Exception:
            pass

    def _snapshot_theme_transition(self) -> None:
        """[ANIM #A3] 主题切换 grab 快照淡出：用旧视觉快照遮住「瞬跳」（EXIT_MS）。

        时机必须在 Colors.refresh()（配色切换）之前 grab——widget.grab() 强制
        重绘，晚于配色变化拿到的是新主题快照，淡出失效。二次切换先关闭旧快照。收尾纪律同
        #A1：移除 effect 与层，防常驻离屏合成。全程吞异常：快照/动画失败
        不阻塞主题切换功能本身。
        """
        try:
            from PyQt5.QtCore import Qt
            from PyQt5.QtWidgets import QLabel

            from ...utils.design_tokens import Animations
            from ...utils.motion import fade_widget
            from ...utils.theme_refresh import ThemeRefreshCoordinator as _TRC

            epoch = _TRC.get_appearance_epoch()
            top = self.window()
            if top is None or not top.isVisible():
                return
            # 旧快照层立即销毁（新切换马上要 grab 新快照，旧层无保留价值）
            old = getattr(self, "_theme_fade_overlay", None)
            if old is not None:
                try:
                    # deleteLater 执行前仍会收到动画节拍。先停旧动画再撤下快照。
                    if (animation := getattr(old, "_fade_anim", None)) is not None:
                        animation.stop()
                    old.close()
                    old.deleteLater()
                except RuntimeError:
                    pass
                self._theme_fade_overlay = None
            pix = top.grab()
            if epoch != _TRC.get_appearance_epoch():
                return  # grab 期间发生并发切换，放弃本次
            overlay = QLabel(top)
            overlay.setPixmap(pix)
            overlay.setGeometry(top.rect())
            overlay.setScaledContents(True)
            overlay.setAttribute(Qt.WA_TransparentForMouseEvents)
            overlay.show()
            overlay.raise_()
            self._theme_fade_overlay = overlay

            def _cleanup():
                try:
                    overlay.setGraphicsEffect(None)
                    overlay.close()
                    overlay.deleteLater()
                    if getattr(self, "_theme_fade_overlay", None) is overlay:
                        self._theme_fade_overlay = None
                except RuntimeError:
                    pass

            fade_widget(overlay, 0.0, duration=Animations.EXIT_MS, on_finished=_cleanup)
        except Exception:
            pass  # 快照/动画失败不阻塞主题切换

    def refresh_theme(self):
        """ThemeManager 统一刷新入口（dispatch_refresh 调用）"""
        # dispatch_refresh = 主题发生变更 → scope="theme"
        # [PERF #I2] 主题变更 → 重判聊天区实底（纯色刷 / 壁纸还原，幂等）。
        # 主装配与兜底装配共用 host（MainWidget），此处一处联动覆盖两路径。
        # ⚠️ batched 路径不经过本方法（直接调 _apply_runtime_ui_settings），
        # 同口径调用必须同时存在于该方法颜色块内，两处不可删任一处。
        try:
            from ..modules.chat_area_module import apply_chat_surface_opaque

            apply_chat_surface_opaque(self)
        except Exception:
            pass  # 模块 / 主题系统未就绪不阻塞主题刷新
        # [首屏一次显示] 等待中的遮罩按新主题重刷（未激活时零开销）
        self._history_first_paint_theme_changed()
        from ...utils.theme_refresh import ThemeRefreshCoordinator

        scope = ThemeRefreshCoordinator.pending_window_scope(self, "theme")
        self._apply_runtime_ui_settings(scope=scope, _skip_global=True)

    # ── 多窗口批处理：避免每个窗口重复执行全局操作 ──
    _theme_batch_timer = None
    _theme_batch_scope = None
    # 待刷 scope 哨兵：None=无待刷；"_full"=本批已合并为全量；其余为精确 scope
    _BATCH_SCOPE_FULL = "_full"

    def _on_settings_config_changed(self):
        """外观设置变更 → 读取 LLMSettingsCard 标记的变更类型，按需刷新

        多窗口优化：使用 debounce timer 批量处理所有窗口的刷新。
        全局操作（Colors.refresh / setTheme）只执行一次，
        然后逐个窗口执行 per-window 样式更新，避免竞态和重复开销。
        """
        self._load_model_configs()
        # 从 LLMSettingsCard 读取变更类型（消双刷后，这是唯一触发路径）
        from ..cards.settings.llm_settings_card import LLMSettingsCard

        scope = LLMSettingsCard._last_change_type
        LLMSettingsCard._last_change_type = None
        # 合并期间新打开的面板会直接读取中间配色。即使随后切回原主题，
        # 这批窗口控件也需要按最终配色刷新一次。重复选择同一主题仍可跳过。
        previous_color = self.__dict__.get("_last_color_key")
        if scope in (None, "theme") and previous_color and previous_color[0] != theme_manager.get_current_theme_id():
            self._last_color_key = None

        # 合并 scope：同一批次（30ms debounce 窗口）出现多种变更类型时合并为
        # 全量（哨兵 _BATCH_SCOPE_FULL）。不得折叠为 "theme"——
        # _apply_runtime_ui_settings(scope="theme") 只刷颜色块、跳过字体块，
        # 折叠会把同批的字体/字号刷新吞掉（云同步一次写回主题+字体+字号
        # 多项的经典场景）。哨兵存在原因：None 双义（无待刷/全量），
        # 已合并全量后若继续用 None 表示，会被后续 scope 当成「本批第一个」覆盖。
        cls = type(self)
        scope = scope or cls._BATCH_SCOPE_FULL
        previous = cls._theme_batch_scope
        if previous == cls._BATCH_SCOPE_FULL or previous == scope:
            pass  # 已全量 / 同类型，保持
        elif previous is None:
            cls._theme_batch_scope = scope
        else:
            cls._theme_batch_scope = cls._BATCH_SCOPE_FULL

        # ── Debounce: 30ms 内的多次配置变更合并为一次刷新 ──
        if cls._theme_batch_timer is not None:
            cls._theme_batch_timer.stop()
        from PyQt5.QtCore import QTimer

        if cls._theme_batch_timer is None:
            cls._theme_batch_timer = QTimer()  # 无 parent，跨窗口存活
            cls._theme_batch_timer.setSingleShot(True)
            cls._theme_batch_timer.timeout.connect(cls._execute_batched_theme_refresh)
        cls._theme_batch_timer.start(30)

    @classmethod
    def _execute_batched_theme_refresh(cls):
        """批量执行跨窗口主题刷新（debounce timer 回调）

        1. 全局操作：Colors.refresh / setTheme / on_theme_changed 只执行一次
        2. Per-window：迭代所有窗口执行样式更新
        """
        from ...utils.theme_refresh import ThemeRefreshCoordinator

        ThemeRefreshCoordinator.timer_start("batched_total")

        # 修 #3 timer：单触发 timer 触发后置 None 前显式释放，避免无 parent QTimer 残留
        if cls._theme_batch_timer is not None:
            try:
                cls._theme_batch_timer.deleteLater()
            except RuntimeError:
                pass
        cls._theme_batch_timer = None
        final_scope = cls._theme_batch_scope
        cls._theme_batch_scope = None
        # 哨兵映射："_full" → None（_apply_runtime_ui_settings 的全量语义）
        if final_scope == cls._BATCH_SCOPE_FULL:
            final_scope = None

        # ── 全局操作：只执行一次 ──
        ThemeRefreshCoordinator.timer_start("global")
        # [ANIM #A3] 配色切换前 grab 旧视觉快照（晚于 Colors.refresh 即失效）
        # 本方法是 classmethod，快照在实例上（grab self.window()）→ 按顶层窗口去重
        # 后逐实例调用：Tab 模式下多个窗口共享同一顶层，去重防同一 top 重复 grab
        # 叠出多层遮罩；顶层不可见时由 _snapshot_theme_transition 内部自行跳过。
        try:
            _snapped_tops: list = []
            for _w in window_registry.alive_window_instances():
                if getattr(_w, "_is_destroyed", False):
                    continue
                _top = _w.window()
                if _top is None or not _top.isVisible():
                    continue
                if any(_t is _top for _t in _snapped_tops):
                    continue
                _snapped_tops.append(_top)
                _w._snapshot_theme_transition()
        except Exception:
            pass  # 快照失败不阻塞主题切换
        Colors.refresh()
        try:
            from ...qt.config import Theme, setTheme

            if theme_manager.is_light_theme():
                setTheme(Theme.LIGHT)
            else:
                setTheme(Theme.DARK)
        except Exception:
            pass
        # [T12] on_theme_changed（EV_THEME_CHANGED publish）移到 setTheme 之后：
        # 先同步控件主题，再让插件卡按最终主题刷新。
        # 铁律：仍居全局段（先于 per-window 循环）、无条件 publish（勿加 scope 过滤）
        ThemeRefreshCoordinator.timer_start("ev_publish")
        theme_manager.on_theme_changed()
        ThemeRefreshCoordinator.timer_end("ev_publish")
        ThemeRefreshCoordinator.timer_end("global")

        # ── Per-window：所有窗口执行样式更新 ──
        # Tab 模式下仅刷新可见窗口，非可见窗口标记延迟刷新（切换到该 tab 时补刷）
        ThemeRefreshCoordinator.timer_start("windows")
        _tab_active_win = _tm = None
        try:
            from ..tab_manager_window import TabManagerWindow as _TMW

            _tm = _TMW.get_instance()
            if _tm is not None and _tm.isVisible():
                _tab_active_win = _tm.get_current_window()
        except Exception:
            pass
        windows = window_registry.alive_window_instances()
        for win in windows:
            if getattr(win, "_is_destroyed", False):
                continue
            scope = ThemeRefreshCoordinator.pending_window_scope(win, final_scope)
            # Tab 模式下非可见窗口跳过刷新，标记延迟
            if _tab_active_win is not None and win is not _tab_active_win and win.window() is _tm:
                win._theme_needs_refresh_scope = scope
                win._theme_needs_refresh = True
                continue
            _wid = win.__dict__.get("_window_id", "?")
            try:
                ThemeRefreshCoordinator.timer_start(f"win-{_wid}")
                win._apply_runtime_ui_settings(scope=scope, _skip_global=True)
                ThemeRefreshCoordinator.timer_end(f"win-{_wid}")
                win._theme_needs_refresh = False
            except Exception as e:
                logger.warning(f"[batched theme refresh] window {win._window_id}: {e}")
        ThemeRefreshCoordinator.timer_end("windows")

        # 对话窗口已按 scope 处理；其余登记目标（含主框架、插件弹窗和装饰层）各刷一次。
        theme_manager.refresh_registered_targets(exclude=windows)

        ThemeRefreshCoordinator.timer_end("batched_total")
        # 超过阈值就自动打一条 warning 摘要（不依赖 DRIFOX_DEBUG_THEME_PERF）：
        # 主题切换慢的时候用户不会记得开环境变量，慢路径必须自己留证据。
        try:
            ThemeRefreshCoordinator.dump_slow()
        except Exception:
            pass

    def _on_providers_config_changed(self, *_):
        """同步窗口自己的模型选择和上下文预算。定时刷新与设置页各自订阅。"""
        self._load_model_configs()
        # 预算可能来自连接级字段（saved_providers 的「最大Token」/服务商默认），
        # 与模型级 overrides 一样必须立即落地：_load_model_configs 尾部的刷新走
        # 常规节流，落在 0.5s 窗口内会被静默丢弃（2026-11-16 同源缺陷）。
        try:
            self._refresh_context_usage_indicator(force=True)
        except Exception as e:
            logger.debug(f"[ProvidersConfig] 圆环刷新失败: {e}")

    def _execute_skill_toggle(self, skill_name: str, enable: bool):
        """执行技能启用/禁用（FUNCTION 命令，不发送消息给 LLM）"""
        from ...dependencies import base_settings
        from ...qt.info_bar import InfoBar

        cfg = base_settings()
        enabled_skills = cfg.llm_enabled_skills.value.copy() if cfg.llm_enabled_skills.value else []
        changed = False
        if enable:
            if skill_name not in enabled_skills:
                enabled_skills.append(skill_name)
                changed = True
                msg = f"「{skill_name}」已添加到系统提示词"
            else:
                msg = f"「{skill_name}」已是启用状态"
        else:
            if skill_name in enabled_skills:
                enabled_skills.remove(skill_name)
                changed = True
                msg = f"「{skill_name}」已从系统提示词中移除"
            else:
                msg = f"「{skill_name}」已是禁用状态"

        if changed:
            cfg.set(cfg.llm_enabled_skills, enabled_skills, save=True)
            _bottom_notice(
                self, InfoBar.success, title="技能" + ("已启用" if enable else "已禁用"), content=msg, duration=2000
            )
        else:
            _bottom_notice(
                self, InfoBar.info, title="技能" + ("已启用" if enable else "已禁用"), content=msg, duration=1500
            )
        self._clear_input_area()
        if not self._is_streaming:
            self.input_area.toggle_send_button(True)

    def _on_model_overrides_changed(self, overrides=None):
        """模型级参数/能力声明变更（LLM.ModelOverrides）→ 本窗口同步刷新。

        覆盖面：任意标签页改「上下文长度」「声明_上下文长度」等六键、温度等
        模型级参数，以及能力弹窗保存声明。三处消费点都读这张表：
          1. 上下文圆环 —— 预算变了必须立即重画（force 绕过节流，否则落在
             上一轮 0.5s 窗口内的刷新会被静默丢弃）
          2. 模型参数卡 —— 与 _get_current_model_config 同口径重新装载
          3. 模型选择卡 —— 能力胶囊（上下文/思考）随声明变化
        各窗口维护自己的 _current_provider_name，同一 override 只对选中该模型
        的窗口可见，其余窗口刷新是幂等空操作。
        """
        if getattr(self, "_is_destroyed", False):
            return
        try:
            self._refresh_context_usage_indicator(force=True)
        except Exception as e:
            logger.debug(f"[ModelOverrides] 圆环刷新失败: {e}")
        try:
            self._update_settings_effort_btn()
        except Exception as e:
            logger.debug(f"[ModelOverrides] 思考强度显示刷新失败: {e}")
        # 卡片重建延后到下一拍：本信号可能正是在 ModelConfigCard.configApplied
        # 的发射栈里（用户点保存 → _on_config_applied → cfg.set → 此处），
        # 当场 set_config 会在控件发信号的栈内清空并重建同一批控件。
        from PyQt5.QtCore import QTimer

        QTimer.singleShot(0, self._refresh_model_cards_after_overrides)

    def _refresh_model_cards_after_overrides(self):
        """ModelOverrides 变更后的卡片刷新（事件循环下一拍，避免重建发射中的控件）"""
        if getattr(self, "_is_destroyed", False):
            return
        card_manager = getattr(self, "_card_manager", None)
        if card_manager is None:
            return
        # 隐藏的卡片首次显示会自行重新装载，此处只刷可见的，避免无谓开销
        try:
            if card_manager.is_card_visible("model_config", self._window_id):
                self._load_model_config_to_card()
        except Exception as e:
            logger.debug(f"[ModelOverrides] 参数卡刷新失败: {e}")
        try:
            if self._model_selector_visible():
                self._load_model_selector_to_card()
        except Exception as e:
            logger.debug(f"[ModelOverrides] 模型选择卡刷新失败: {e}")

    def _safe_refresh(self, widget, method_name: str = "refresh_style") -> None:
        """周期内刷新去重 + 隐藏门控：同一 widget 的同名刷新方法每周期只调一次。

        5a（颜色）与 5b（字体）块对同一批浮动卡片的 refresh_style 重复调用
        是已知冗余（setStyleSheet 解析 + 向下传播非免费）。周期集合在
        _apply_runtime_ui_settings 入口重置。

        [PERF] 隐藏门控：仅在 widget **类上实现了 `_theme_needs_refresh`
        协议**时生效（协议语义 = 该卡自带显示期补刷链路，如 CardContainer
        的 showEvent、LLMSettingsCard 的 showEvent）。隐藏卡用户看不见，
        刷新纯属白付；置脏后由补刷链路自愈。无协议的卡保守照刷，避免
        主题更新永久丢失。

        [I5] 外观纪元短路：batched 全局段的 EV_THEME_CHANGED 派发
        （UIPluginRegistry._on_theme_changed_event → ensure_theme_fresh）
        已把可见卡刷到当前纪元并打 `_drifox_theme_epoch`，本方法原有
        `_refreshed_in_cycle` 键对此不可见（EV 链先于 per-window 循环执行、
        不写本窗口 set）→ 同一卡被 refresh_style 双刷（约 ×2 单批 141ms）。
        纪元相等即短路：①字体/字号变更同样无条件 bump 纪元，EV 链刷过的
        卡 refresh_style 本就颜色+字体双敏感完整重建，5b 短路不漏刷；
        ②隐藏卡 mark_theme_dirty 纪元落后 → 不短路，照常走置脏门控；
        ③非 batched 单窗口路径不经 EV、纪元未 bump → 不短路照刷。
        """
        if widget is None or not hasattr(widget, method_name):
            return
        try:
            from ...utils.theme_refresh import ThemeRefreshCoordinator

            if getattr(widget, "_drifox_theme_epoch", None) == ThemeRefreshCoordinator.get_appearance_epoch():
                return
        except RuntimeError:
            return  # C++ 对象已销毁
        except Exception:
            pass  # 协调器不可用等异常：保守照刷
        key = (id(widget), method_name)
        if key in self._refreshed_in_cycle:
            return
        self._refreshed_in_cycle.add(key)
        if method_name == "refresh_style" and hasattr(type(widget), "_theme_needs_refresh"):
            try:
                if not widget.isVisible():
                    widget._theme_needs_refresh = True
                    return
            except RuntimeError:
                return  # C++ 对象已销毁
        import time as _time

        _t0 = _time.perf_counter()
        try:
            getattr(widget, method_name)()
        except Exception as e:
            logger.warning(f"[theme refresh] {type(widget).__name__}.{method_name}: {e}")
        else:
            # 打周期标：跨链去重（见 _apply_runtime_ui_settings 的 begin_refresh_cycle）
            from ...utils.theme_refresh import ThemeRefreshCoordinator

            try:
                widget._last_theme_refresh_cycle = ThemeRefreshCoordinator.get_refresh_cycle()
            except Exception:
                pass  # C++ 已销毁或其他异常：打标失败不影响刷新结果
            _ms = (_time.perf_counter() - _t0) * 1000
            if _ms >= 25:
                self._slow_refresh_cards.append(f"{type(widget).__name__}={_ms:.0f}ms")

    def _safe_refresh_tooltips(self) -> None:
        """refresh_all_tooltips 的周期内去重（主题块与字体块各有一处调用）。"""
        if getattr(self, "_tooltips_refreshed_in_cycle", False):
            return
        self._tooltips_refreshed_in_cycle = True
        try:
            from ..simple_hover_tooltip import refresh_all_tooltips

            refresh_all_tooltips()
        except Exception as e:
            logger.warning(f"[theme refresh] refresh_all_tooltips: {e}")

    def _apply_runtime_ui_settings(self, scope=None, _skip_global=False):
        """
        统一刷新 UI 外观，按变更类型分流。

        scope 取值：
          None          — 全量刷新（未知变化）
          "theme"       — 仅颜色/主题相关，跳过字体操作
          "font_family" — 仅字体族相关，跳过颜色/主题操作
          "font_size"   — 仅字号相关，跳过颜色/主题操作

        _skip_global   — 批处理模式：全局操作（Colors.refresh/setTheme）
                         已由协调器执行，跳过来自本窗口的重复调用。
        """
        from ...utils.theme_refresh import ThemeRefreshCoordinator

        ThemeRefreshCoordinator.timer_start("total")

        # ── 幂等跳过：同一主题重复刷新直接 return ──
        is_color = scope in (None, "theme")
        is_font_family = scope in (None, "font_family")
        is_font_size = scope in (None, "font_size")
        is_font = scope in (None, "font_family", "font_size")

        # ── 幂等跳过：同一主题直接跳过颜色/主题块 ──
        current_theme_id = theme_manager.get_current_theme_id()
        color_key = (current_theme_id, ThemeRefreshCoordinator.get_version())
        if is_color and getattr(self, "_last_color_key", None) == color_key:
            is_color = False

        # ── 幂等跳过：字体族/字号未变则跳过对应块 ──
        # 与颜色缓存同理。云同步场景下 LLMSettingsCard 监听链
        # （30ms debounce）与同步服务兜底（150ms 分片）会对同一次字体变更各刷一遍；
        # 字体块含 findChildren 全树 + MessageCard 重渲，无哨兵即双跑（多窗口 ×2）。
        _not_seen = object()  # 哨兵默认值：属性未设时保证与任何配置值不等
        try:
            _cur_ff = (self.cfg.ui_font_family.value, self.cfg.llm_font_family.value)
            _cur_fs = self.cfg.ui_font_size.value
        except Exception:
            # 读不到配置（窗口构建极早期/降级）→ 每次用新对象，永不命中相等 → 保守照刷
            _cur_ff = _cur_fs = object()
        if is_font_family:
            if getattr(self, "_last_font_family", _not_seen) == _cur_ff:
                is_font_family = False  # 字体族未变，跳过 1/4 字体块
            else:
                self._last_font_family = _cur_ff
        if is_font_size:
            if getattr(self, "_last_font_size", _not_seen) == _cur_fs:
                is_font_size = False  # 字号未变，跳过 3 块与块 2
            else:
                self._last_font_size = _cur_fs
        is_font = is_font_family or is_font_size

        # ── 幂等短路：无任何块需要执行（theme 且主题未变）→ 直接返回 ──
        # scope="theme" 且主题未变时 is_color/is_font 全 False，
        # findChildren 全树扫描 + 公共块 setStyleSheet 均为无意义开销（实测 ~110ms）。
        if not is_color and not is_font:
            ThemeRefreshCoordinator.timer_end("total")
            return

        # Colors.refresh() 在 preamble 中无条件执行，
        # 保证后续公共块中所有 Colors.* 引用使用最新值。
        # 批处理模式下跳过（已由协调器执行）。
        if not _skip_global:
            Colors.refresh()

        # ── 周期内刷新去重（5a + 5b 块对同一 widget 的 refresh_style 重复调用
        # 是已知冗余；set/flag 在每次进入本方法时重置，即一个刷新周期） ──
        self._refreshed_in_cycle: set = set()
        self._tooltips_refreshed_in_cycle = False
        # 慢卡打点（_safe_refresh 累计，5b 结束后汇总输出；常驻但只在慢时落日志）
        self._slow_refresh_cards: list = []
        # 跨链去重周期号：同一张卡被 5a 刷过后，GlobalCardController 等后续
        # 链路（TabManagerWindow._on_theme_changed）靠它跳过重复刷新
        ThemeRefreshCoordinator.begin_refresh_cycle()

        # ── 0. 按需扫描 widget 树，按类型缓存 ──
        # [PERF] 单次 findChildren(QWidget) 全树遍历 + isinstance 分类，
        # 替代多次独立类型 findChildren（每次都是完整树遍历，实测 5 次 ≈ 80ms）。
        # SystemCardFrame 单独扫：_settings_popup 由 GlobalCardController 持有，
        # 不在 self 的 widget 树内。
        ThemeRefreshCoordinator.timer_start("findChildren")
        from PyQt5.QtWidgets import QWidget as _QWidget

        _all_widgets = self.findChildren(_QWidget) if (is_color or is_font) else []
        if is_color or is_font:
            # is_font 含 font_size：正文字号同样走 CSS 变量（--dfx-font-size），
            # 消息卡需要参与刷新；_all_widgets 本就在 is_font 时已扫描，无额外成本。
            _message_cards = [w for w in _all_widgets if isinstance(w, MessageCard)]
        else:
            _message_cards = []
        _base_settings = [w for w in _all_widgets if isinstance(w, BaseSettingsCard)]
        from ...qt.cards import SettingCard

        if is_font_size:
            _setting_cards = [w for w in _all_widgets if isinstance(w, SettingCard)]
        else:
            _setting_cards = []
        # WorktreeSectionWidget 已迁入 worktree-manager 插件，自订 EV_THEME_CHANGED 刷新，此处不再遍历
        from ..cards.settings.system_card_frame import SystemCardFrame

        _popup_frames = self._settings_popup.findChildren(SystemCardFrame) if self._settings_popup else []
        ThemeRefreshCoordinator.timer_end("findChildren")

        # ── 1. 颜色/主题相关块 ──
        if self._first_run_guide is not None:
            self._first_run_guide.refresh_style()
        if is_color:
            if not _skip_global:
                # 同步基础主题
                # （批处理路径已刷，此处是非批处理/单窗口直调兜底，语义一致）
                try:
                    from ...qt.config import Theme, setTheme

                    if theme_manager.is_light_theme():
                        setTheme(Theme.LIGHT)
                    else:
                        setTheme(Theme.DARK)
                except Exception:
                    pass

                theme_manager.on_theme_changed()

            # 对话框背景完全透明，由外层容器兜底，不叠加独立背景层。
            # [T15] 同串短路：主题切换循环内多次进入，同串重写无谓 repolish
            ThemeRefreshCoordinator.timer_start("self_qss")
            set_style_sheet_if_changed(self, "background: transparent;")
            ThemeRefreshCoordinator.timer_end("self_qss")
            self.setAutoFillBackground(False)

            # [PERF #I2] 消息列表（chat_container）实底随主题重判：纯色主题
            # 刷预合成不透明底（滚动 blit），壁纸/动态层主题还原透明。
            # 必须在此处执行而非只放 refresh_theme()：GUI 手动切主题走
            # _execute_batched_theme_refresh → 直接调本方法、不经过
            # refresh_theme，漏掉这一步的窗口（含切回补刷的非活动标签页）
            # 会保留旧主题的实底色，表现为「新开标签页正常、已开标签页
            # 深浅切换后消息列表背景不刷新」。幂等，重复进入无副作用。
            try:
                from ..modules.chat_area_module import apply_chat_surface_opaque

                apply_chat_surface_opaque(self)
            except Exception:
                pass  # 模块 / 主题系统未就绪不阻塞主题刷新
            self._safe_refresh(getattr(self, "_session_bar", None), "refresh_theme")
            self._safe_refresh(getattr(self, "_message_search_bar", None), "refresh_theme")
            # 附件行和翻页入口会跨操作复用。仅刷新当前布局中的控件，跳过已移除的旧页。
            attachments = getattr(self, "_attach_layout", None)
            if attachments is not None:
                for index in range(attachments.count()):
                    self._safe_refresh(attachments.itemAt(index).widget(), "refresh_theme")
            # [首屏一次显示] 同上：等待中的首屏遮罩按新主题重刷（幂等，未激活零开销）
            self._history_first_paint_theme_changed()

            # 分支标签
            ThemeRefreshCoordinator.timer_start("branch_chip")
            if hasattr(self, "_project_label"):
                self._refresh_project_branch_style()

            # 分支标签（git worktree）
            if hasattr(self, "_update_branch"):
                self._update_branch()
            ThemeRefreshCoordinator.timer_end("branch_chip")

            # 时间线节点
            ThemeRefreshCoordinator.timer_start("rings")
            if hasattr(self, "node_preview") and hasattr(self.node_preview, "refresh_theme"):
                self.node_preview.refresh_theme()

            # 上下文圆环 + 编码计划圆环（轨道颜色随深浅模式变化）
            for ring_attr in ("context_usage_ring", "coding_plan_ring"):
                ring = getattr(self, ring_attr, None)
                if ring and hasattr(ring, "refresh_theme"):
                    ring.refresh_theme()
            ThemeRefreshCoordinator.timer_end("rings")

            # 消息卡片主题（per-card 隔离：单卡 refresh_theme 异常不得中断
            # 后续刷新项——2026-09-06 NameError 曾致同窗口输入框/设置弹窗卡片
            # 全部停留在旧主题）
            # [T16] 无需清渲染缓存：lru_cache 已按主题版本分桶（包装函数自动
            # 取 ThemeRefreshCoordinator.get_version() 作 key 前缀），旧版本条目
            # 永不命中，深浅来回切换各自命中各自的桶
            ThemeRefreshCoordinator.timer_start("msg_cards")
            for card in _message_cards:
                if hasattr(card, "refresh_theme"):
                    try:
                        card.refresh_theme()
                    except Exception as e:
                        logger.warning(f"[theme refresh] message card {id(card):#x}: {e}")
            ThemeRefreshCoordinator.timer_end("msg_cards")

            # 自绘 hover tooltip 主题刷新（周期内去重，见 _safe_refresh_tooltips）
            ThemeRefreshCoordinator.timer_start("tooltips")
            self._safe_refresh_tooltips()
            ThemeRefreshCoordinator.timer_end("tooltips")

            # 输入区插件按钮图标随主题切换（浅色/深色图标）
            ThemeRefreshCoordinator.timer_start("plugin_icons")
            self._refresh_plugin_input_button_icons()
            ThemeRefreshCoordinator.timer_end("plugin_icons")

        # ── 2. 字体相关块（font_family + font_size + 全量） ──
        if is_font:
            # 输入区字体：QSS 中 font-family/font-size 声明优先级高于 setFont，
            # 仅 setFont 无法让字体变化生效，必须重建 QSS（refresh_style）。
            # is_color 时 5a 块已调 refresh_style，这里跳过避免重复重建。
            if hasattr(self, "input_area") and hasattr(self.input_area, "refresh_style"):
                if not is_color:
                    self.input_area.refresh_style()
            elif hasattr(self, "input_area"):
                setFont(self.input_area, scale_font_size(15))

            # 递归刷新所有控件字号
            apply_font_size_to_widget(self, 14)

            # 欢迎卡片 tab 条显式适配：CustomTabButton 的文字样式由
            # _apply_label_color 写死 font-size，apply_font_size_to_widget 的
            # setFont 覆盖不到，这里按当前 delta 重设（首次构建同路径）。
            # [T4-2] 复用已扫好的 _message_cards，避免再跑一次全树 findChildren
            # （字体切换热路径上整树扫描实测数十 ms）。
            # _message_cards 在 is_font（含 font_size）时已由 _all_widgets 过滤得到。
            _welcome_cards = _message_cards
            for _card in _welcome_cards:
                if getattr(_card, "role", None) == "welcome" and hasattr(_card, "_apply_welcome_tabs_font"):
                    try:
                        _card._apply_welcome_tabs_font()
                    except Exception:
                        pass

            # 设置弹窗字体
            if self._settings_popup:
                apply_font_size_to_widget(self._settings_popup, 14)

            # 上下文圆环 + 编码计划圆环 tooltip 字号随字号变化
            for ring_attr in ("context_usage_ring", "coding_plan_ring"):
                ring = getattr(self, ring_attr, None)
                if ring and hasattr(ring, "refresh_font_size"):
                    ring.refresh_font_size()

            # 自绘 hover tooltip 字号刷新（周期内去重，见 _safe_refresh_tooltips）
            self._safe_refresh_tooltips()

            # 分支标签（包含字号 + 颜色的样式，字体变化时需同步刷新）
            if hasattr(self, "_project_label"):
                self._refresh_project_branch_style()

        # ── 2.5 会话标题（颜色+字体，主题切换或字体变化时都要更新） ──
        if is_color or is_font:
            if hasattr(self, "title_edit"):
                font_css = get_font_family_css()
                title_style = f"""QLabel {{
                    color: {Colors.TEXT_PRIMARY};
                    {font_size_css(15)}
                    font-weight: bold;
                    padding: 0px 4px;
                    border-radius: 10px;
                    background-color: transparent;
                    {font_css}
                }}
                QLabel:hover {{
                    background-color: {Colors.HOVER_BG};
                }}
                QLineEdit {{
                    color: {Colors.TEXT_PRIMARY};
                    {font_size_css(15)}
                    font-weight: bold;
                    padding: 0px 4px;
                    border-radius: 10px;
                    background-color: transparent;
                    border: none;
                    {font_css}
                }}
                QLineEdit:focus {{
                    background-color: {Colors.HOVER_BG_STRONG};
                    border: 1px solid {Colors.BORDER};
                }}
                """
                self.title_edit.setStyleSheet(title_style)

        # ── 3. 字号专属块（仅 font_size + 全量，不涉及字族变化） ──
        if is_font_size:
            # 所有 SettingCard 图标大小随字号缩放
            # （含设置弹窗：_settings_popup 由 GlobalCardController 持有，
            #   不在 self 的 widget 树内，findChildren 扫不到，需单独刷）
            icon_sz = scale_icon_size(16)
            for card in _setting_cards:
                card.setIconSize(icon_sz, icon_sz)
            if self._settings_popup:
                for card in self._settings_popup.findChildren(SettingCard):
                    card.setIconSize(icon_sz, icon_sz)

        # ── 4. 消息卡 viewer 渲染（仅 font_family + 全量） ──
        # 字体走 :root CSS 变量：refresh_font 一次 IPC 让已存在的卡片（含池化
        # 复用、骨架未重建的）全部跟随，旧的 _schedule_render 只重渲正文
        # #content-placeholder，换不掉 <style> 里的字体声明（字体不刷新的根因）。
        if is_font_family or is_font_size:
            for card in _message_cards:
                viewer = getattr(card, "viewer", None)
                if viewer is None:
                    continue
                if hasattr(viewer, "refresh_font"):
                    try:
                        viewer.refresh_font()
                    except Exception as e:
                        logger.warning(f"[font refresh] message card {id(card):#x}: {e}")
                elif hasattr(viewer, "_schedule_render"):
                    viewer._schedule_render(immediate=True)

        # ── 5. 公共块 ──
        # [PERF] 拆分颜色/字体：字体变化时（is_color=False）跳过纯颜色刷新，
        # 避免数百次 setStyleSheet 重复设置相同颜色样式（实测 ~30ms 纯浪费）。
        if is_color:
            # ── 5a. 颜色相关公共块（仅主题/深浅变化时执行） ──
            ThemeRefreshCoordinator.timer_start("cards_5a")
            # 窗口标题栏
            title_bar = self.get_title_bar()
            if hasattr(title_bar, "refresh_style"):
                title_bar.refresh_style()
            # 输入卡片 + 底部工具栏条背景
            self._apply_bottom_input_stack_style()
            # 模型按钮容器（一体化视觉：无背景胶囊，去卡中卡）
            if hasattr(self, "_model_btn_container"):
                self._model_btn_container.setStyleSheet("""
                    background: transparent;
                    border: none;
                """)
                # 同步刷新模型胶囊内竖向分隔线（主题色跟随 BORDER）
                for _sep in (getattr(self, "_model_sep_name", None), getattr(self, "_model_sep_usage", None)):
                    if _sep is not None:
                        _sep.setStyleSheet(f"background: {Colors.BORDER};")
            if hasattr(self, "_toolbar_capsule"):
                self._toolbar_capsule.setStyleSheet("""
                    background: transparent;
                    border: none;
                """)
            # 输入区样式（含文本框 + 下拉框，主题色敏感 → 每次必刷）
            if hasattr(self, "input_area") and hasattr(self.input_area, "refresh_style"):
                self.input_area.refresh_style()
            # 发送按钮
            if hasattr(self, "input_area") and hasattr(self.input_area, "_apply_send_btn_style"):
                self.input_area._apply_send_btn_style()
            # 设置弹窗 — 子卡片主题样式
            # [T22] 隐藏白刷门控：弹窗已构建但不可见且纯主题 scope → 置脏跳过
            # 本段重型刷新（0.7s 级），显示时 showEvent →
            # _refresh_appearance_from_config 补刷自愈。保守起见 font scope
            # 不门控（补刷链虽覆盖字号，但避免低频打开弹窗触发放大刷新）。
            # 只门控弹窗自身刷新（frames/命名卡/sep/弹窗本体），后续 5a 其余
            # 刷新（含窗口内 BaseSettingsCard 循环）不受影响。
            _popup_hidden_skip = (
                self._settings_popup is not None and not self._settings_popup.isVisible() and not is_font
            )
            if _popup_hidden_skip:
                self._settings_popup._theme_needs_refresh = True
            else:
                if self._settings_popup:
                    for frame in _popup_frames:
                        self._safe_refresh(frame)
                    for card in self._settings_popup.appearance_cards():
                        self._safe_refresh(card)
                    # 刷新设置弹窗分隔标签
                    if hasattr(self._settings_popup, "_refresh_sep_labels"):
                        self._settings_popup._refresh_sep_labels()
                self._safe_refresh(self._settings_popup)
            # 设置卡片（全窗口递归）
            for card in _base_settings:
                self._safe_refresh(card)
            # [PERF] 此处原有无条件 self._safe_refresh(self._settings_popup)，
            # 绕过上方 T22 隐藏门控（该调用在 else 块之外）——弹窗隐藏时
            # 本卡重型刷新（1087 子控件，实测单次 ~260ms，其内部 24 个
            # ScrollArea 再各刷一次 ~500ms）被白付。可见时该调用被 _safe_refresh
            # 周期去重命中 else 块内的同 key 调用，本就是 no-op。删除后：
            # 可见路径不变（else 块内已刷），隐藏路径交 showEvent 补刷自愈。
            # 浮动卡片
            for card in (
                self._question_floating_widget,
                self._permission_floating_widget,
                self._share_card_content,
                getattr(self, "_question_edge", None),
                getattr(self, "_composer_tray", None),
                self._undo_delete_card,
                # 排队消息卡（input_card_module 装配）：漏刷会导致切主题后
                # 卡片停在构造时主题（浅→深仍是白底白页眉）
                getattr(self, "_queue_message_card", None),
            ):
                self._safe_refresh(card)
            # 卡片容器
            self._safe_refresh(getattr(self, "_top_card_container", None))
            self._safe_refresh(getattr(self, "_bottom_card_container", None))
            # L1 补全容器（透明承托，刷新以保持与卡片表面一致）
            self._safe_refresh(getattr(self, "_completion_container", None))
            # 命令卡片
            self._safe_refresh(getattr(self, "_command_card", None))
            # 文件提及卡片（滚动条颜色随主题）
            self._safe_refresh(getattr(self, "_file_mention_card", None))
            # 模型选择卡片
            # 🛡️ 懒创建框架下 _model_selector_card 可能仍为 None（deferred 链未执行），
            # 必须判 None 而非 hasattr（属性恒存在，值为 None 时 hasattr 返回 True）
            self._safe_refresh(getattr(self, "_model_selector_card", None))
            # 项目选择面板已迁入 history-manager 插件（左侧停靠区历史卡内），
            # 样式由插件页自身 refresh_style 负责（宿主不再持有卡片引用）
            # 工具控制卡片
            self._safe_refresh(getattr(self, "_tool_control_card", None))
            ThemeRefreshCoordinator.timer_end("cards_5a")

        # ── 5b. 字体相关公共块（颜色或字体变化时都执行） ──
        ThemeRefreshCoordinator.timer_start("cards_5b")
        # 内嵌 font_size_css / get_font_family_css 的浮动卡片：
        #   - 5a/5b 通过 _safe_refresh 周期内自动去重，5b 跳过 5a 已刷卡片
        #   - 字体变化：5a 不走 → 这里补一次刷新，否则字号/字族切换时
        #     内嵌硬编码 font-size 的 QSS 不重建，setFont 被 QSS 盖住，视觉不响应
        self._refresh_floating_cards_font_style()
        self._safe_refresh(getattr(self, "_model_selector_card_content", None))
        # 模型按钮文字（含 font_size_css，颜色+字体双敏感）
        if hasattr(self, "_model_btn_text"):
            self._model_btn_text.setStyleSheet(self._get_model_btn_text_style())
        # 参数配置按钮的思考强度胶囊（颜色+字体双敏感，走完整刷新保留等级色）
        if hasattr(self, "effort_btn"):
            self._update_settings_effort_btn()
        # 模型按钮服务商 icon：pixmap 是静态位图，主题切换后不会自动更新 ——
        # 用当前主题重设（含自定义服务商回退图标）
        self._refresh_provider_icon_pixmap()

        if is_color:
            self._last_color_key = (current_theme_id, ThemeRefreshCoordinator.get_version())
        ThemeRefreshCoordinator.timer_end("cards_5b")
        if self._slow_refresh_cards:
            logger.warning(f"[theme refresh] 慢刷新卡: {' '.join(self._slow_refresh_cards)}")
            self._slow_refresh_cards.clear()
        ThemeRefreshCoordinator.timer_end("total")

    def _refresh_floating_cards_font_style(self):
        """刷新内嵌 font_size_css / get_font_family_css 的浮动卡片

        字号/字族切换走 _apply_runtime_ui_settings → 5b 块调用本方法。
        5a 颜色块已对部分卡片 refresh_style，但 5a 不走 is_font 分支 →
        本方法独立覆盖字体变化路径，避免内嵌硬编码 font-size 的 QSS
        不重建导致 setFont 被 QSS 盖住（视觉不响应）。

        只刷宿主自有卡（上方 9 张）。UI 插件浮动卡的主题/字体刷新由
        EV_THEME_CHANGED → UIPluginRegistry 全量派发承接（T12 删除了本方法
        尾部的插件卡直调块，消除与 registry 路径的双刷）。
        """
        # ── 主窗口内嵌浮动卡片（周期内去重：5b 跳过 5a 已刷卡片） ──
        for card in (
            self._question_floating_widget,
            self._permission_floating_widget,
            self._share_card_content,
            getattr(self, "_question_edge", None),
            self._undo_delete_card,
            # 排队消息卡（与 5a 同口径；字体变化路径 5a 不走，靠这里补刷）
            getattr(self, "_queue_message_card", None),
            getattr(self, "_command_card", None),
            getattr(self, "_file_mention_card", None),
            getattr(self, "_tool_control_card", None),
        ):
            self._safe_refresh(card)
