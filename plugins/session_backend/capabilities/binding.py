"""保持调用者的作用域，单参数工厂不接收上下文。"""

from drifox_zero.capabilities.pool import provider_arity


def adapt(factory):
    if provider_arity(factory) == 2:
        return factory
    return lambda host, ctx: factory(host)
