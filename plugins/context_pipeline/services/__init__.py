def register_system(pool):
    from .api import register

    pool["context.implementation.register"](register)
