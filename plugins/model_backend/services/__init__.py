def register_system(pool):
    from .api import register

    pool["model.implementation.register"](register)
