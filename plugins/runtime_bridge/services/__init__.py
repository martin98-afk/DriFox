def register_system(pool):
    from .api import register

    pool["runtime.implementation.register"](register)
