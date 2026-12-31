"""插件工具过滤器由工具运行时发布，并随调用方作用域销毁。"""

from typing import Any


def tool_inject(host: Any, ctx: Any):
    """UI 与工具共用同一授权口径。过滤器归属必须与当前插件和试载事务一致。"""
    from weakref import ref

    from drifox_zero.capabilities.injection import BoundResource

    plugin = ctx.plugin
    detach = None

    def api() -> dict:
        from ..toolkit.registry import ToolRegistry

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
