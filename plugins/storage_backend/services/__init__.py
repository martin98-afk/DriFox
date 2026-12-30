def _store():
    from ..store.session_store import SessionStore

    return SessionStore.get_instance()


def _history():
    from ..utils.history_manager import shared_history

    return shared_history()


def register_system(pool):
    pool["storage.implementation.register"](_register)


def _register(services):
    from .api import register

    register(services)
    services.provide("store", _store)
    services.provide("history", _history)
    from ..registries.fallback import BuiltInNoopStorageEngine

    services.provide("unavailable", BuiltInNoopStorageEngine)
