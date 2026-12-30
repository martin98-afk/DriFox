def register_system(pool):
    from .api import register

    pool["event.implementation.register"](register)
