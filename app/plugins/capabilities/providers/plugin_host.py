# -*- coding: utf-8 -*-
"""插件宿主补载能力：plugin.reload_components（UI surface）。

B 项（内置插件启停去双通道）的宿主侧封装：worker 线程只写启停配置，全组件
口径的补载/补卸载与 plugin_changed 广播收敛到本能力，由插件市场主线程在
worker 完成后调用。私有性封装在主程序侧——PluginHostService 的内部方法不
暴露给插件（架构红线：插件禁止直接 import 主程序内部包）。
"""

from __future__ import annotations

from typing import Any

from loguru import logger


def tool_inject(host: Any, ctx: Any):
    """UI 与工具共用同一授权口径。过滤器归属必须与当前插件和试载事务一致。"""
    from weakref import ref

    from app.plugins.capabilities.injection import BoundResource

    plugin = ctx.plugin
    detach = None

    def api() -> dict:
        from app.tools.registry import ToolRegistry

        registry = ToolRegistry.get_instance()

        def validate(owner: str) -> None:
            if plugin and owner != plugin:
                raise PermissionError(f"插件 {plugin} 只能管理自己的工具过滤器")

        def register(owner, fn):
            nonlocal detach
            validate(owner)
            check = ctx.check_access
            if check is None or ctx.scope is None:
                return registry.register_schema_filter(owner, fn)
            if not callable(fn):
                raise TypeError("schema filter 必须可调用")

            def apply(schemas, context):
                try:
                    check()
                except PermissionError:
                    # 取快照后插件可能已退役。只有当前回调仍在表中时才移除。
                    cleanup()
                    return schemas
                return fn(schemas, context)

            # 旧代和候选版本可能同时存在。清理只持有弱引用，不让已替换的插件代码常驻。
            current = ref(apply)

            def cleanup():
                if action := current():
                    registry.unregister_schema_filter(owner, expected=action)

            # 与工具试载提交使用一致的锁顺序。检查与登记之间不能由另一个线程切换作用域。
            with ctx.registry._lock:
                resource = BoundResource(ctx, "tool.inject", cleanup)
                try:
                    registry.register_schema_filter(owner, apply)
                except Exception:
                    resource.close()
                    raise
                if detach is not None:
                    detach()
                detach = resource.close

        def unregister(owner):
            nonlocal detach
            validate(owner)
            if ctx.check_access is None:
                return registry.unregister_schema_filter(owner)
            with ctx.registry._lock:
                ctx.check_access()
                registry.unregister_schema_filter(owner)
                if detach is not None:
                    detach()
                    detach = None

        return {
            "register_schema_filter": register,
            "unregister_schema_filter": unregister,
            "apply_schema_filters": registry.apply_schema_filters,
        }

    return api


def reload_components(host: Any):
    """插件启停后的全组件补载/补卸载（含 plugin_changed 后置广播）。

    返回 ``(name: str, enabled: bool) -> dict``（各组件重载结果；插件名不存在
    或异常时返回 {}）。

    - enabled=True：``PluginHostService._reload_single_plugin(name, "__manifest__")``
      遍历插件全部已声明组件精准加载（与 enable_plugin 原联动加载同口径）
    - enabled=False：``_cleanup_removed_plugin_components`` 按「插件已删除」语义
      全组件清理（与 disable_plugin 原联动卸载同口径）
    - 完成后 emit_plugin_changed（hook + UI 广播一次到位，消费方不见中间态）
    """

    def _reload(name: str, enabled: bool) -> dict:
        try:
            from app.core.services.plugin_host_service import PluginHostService
            from app.plugins.kernel import KNOWN_COMPONENTS
            from app.plugins.managers.plugin_manager import PluginManager

            svc = PluginHostService.get_instance()
            if enabled:
                result = svc._reload_single_plugin(name, "__manifest__")
            else:
                pm = PluginManager.get_instance()
                plugin = pm.get_plugin(name)
                components = (
                    dict(plugin.components)
                    if plugin is not None and isinstance(getattr(plugin, "components", None), dict)
                    else {}
                )
                manifest = (
                    dict(plugin.manifest)
                    if plugin is not None and isinstance(getattr(plugin, "manifest", None), dict)
                    else None
                )
                result: dict = {k: (0 if k == "agents" else False) for k in KNOWN_COMPONENTS}
                if getattr(pm, "_pending_gate_changes", None):
                    svc._apply_gate_changes(pm, name)
                svc._cleanup_removed_plugin_components(
                    name, components, result, tuple(KNOWN_COMPONENTS), manifest=manifest,
                    plugin_dir=getattr(plugin, "path", None),
                )
            # plugin_changed 后置：补载完成后才广播（hook + UI 一次到位），两分支统一
            svc.emit_plugin_changed(result, name, action="enabled" if enabled else "disabled")
            return result
        except Exception as e:  # noqa: BLE001 — 补载失败不阻断市场 UI 回调链
            logger.warning(f"[Capability:plugin.reload_components] 补载失败 ({name}, enabled={enabled}): {e}")
            return {}

    return _reload

def enable_disable(host: Any, ctx: Any = None):
    """插件启用/禁用宿主封装：``plugin.enable`` 的 provider。

    把「写配置（load_components=False）→ 全组件补载/清理 → plugin_changed
    → 刷新侧栏」这条编排收敛在宿主侧，调用方插件不必自己实现补载链
    （自实现会出现「worker 完整加载 + 主线程补载」双通道，UI 组件被 exec 两轮）。

    返回 ``(name: str, enabled: bool) -> dict``：
        {"ok": bool, "name": str, "enabled": bool, "reason": str}
    reason: "" 成功 / missing 插件不存在 / self 拒绝禁用自身 /
            protected 核心插件不可禁用 / no_change 状态未变化（幂等）/
            timeout 主线程投递等待超时 / unavailable 无主线程投递桥 /
            error 编排抛异常（detail 带原始消息）
    """
    caller = str(getattr(ctx, "plugin", "") or "")

    def set_enabled(name: str, enabled: bool = True) -> dict:
        target = str(name or "").strip()
        want = bool(enabled)
        if not target:
            return {"ok": False, "name": "", "enabled": want, "reason": "missing"}
        # 禁用自身会被连带卸载调用方 UI（回调仍在栈上），直接拒绝
        if caller and target == caller and not want:
            return {"ok": False, "name": target, "enabled": False, "reason": "self"}

        box: dict = {}

        def _apply() -> None:
            try:
                _apply_inner()
            except Exception as e:  # noqa: BLE001 - 异常转成可诊断的 reason，不吞成 timeout
                logger.warning(f"[Capability:plugin.enable] 启停编排失败 ({target}, enabled={want}): {e}")
                box.update(ok=False, name=target, enabled=want, reason="error", detail=str(e)[:200])

        def _apply_inner() -> None:
            from app.plugins.managers.plugin_manager import PluginManager

            pm = PluginManager.get_instance()
            if pm.get_plugin(target) is None:
                box.update(ok=False, name=target, enabled=want, reason="missing")
                return
            before = pm.is_enabled(target)
            if before == want:
                box.update(ok=True, name=target, enabled=want, reason="no_change")
                return
            if want:
                pm.enable_plugin(target, load_components=False)
            else:
                pm.disable_plugin(target, load_components=False)
            after = pm.is_enabled(target)
            if after == before:
                # _NON_DISABLEABLE 拒绝禁用时只记 warning 不抛异常，靠状态比对识别
                box.update(ok=False, name=target, enabled=before, reason="protected")
                return
            # 全组件补载/清理 + plugin_changed（与插件市场同一封装，避免双通道）
            reload_components(host)(target, want)
            try:
                from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

                UIPluginRegistry.get_instance().refresh_sidebar_launcher()
            except Exception as e:  # noqa: BLE001 - 侧栏刷新失败不影响启停结果
                logger.warning(f"[Capability:plugin.enable] 刷新侧栏失败 ({target}): {e}")
            box.update(ok=True, name=target, enabled=want, reason="")

        from app.core.services.plugin_host_service import run_on_main_thread

        dispatched = run_on_main_thread(_apply, wait=True, timeout=25.0)
        if box:
            return box
        return {
            "ok": False,
            "name": target,
            "enabled": want,
            "reason": "timeout" if dispatched else "unavailable",
        }

    return set_enabled
