def register_system(pool):
    from .api import register

    pool["hook.implementation.register"](register)
