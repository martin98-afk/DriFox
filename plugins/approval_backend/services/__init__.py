def register_system(pool):
    from .api import register

    pool["permission.implementation.register"](register)
