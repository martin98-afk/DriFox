"""存储引擎契约和选择器。"""

from drifox_zero.application import exports


def _storage():
    from ..contracts import storage

    return exports(
        storage,
        "SessionBranchSaveCapability",
        "SessionBulkGetCapability",
        "SessionChangeCapability",
        "SessionFullReadCapability",
        "SessionHeaderCapability",
        "SessionSearchCapability",
        "SessionStreamCapability",
        "SessionWindowCapability",
        "SessionUsageReadCapability",
    )


def _storage_registry():
    from ..registries import storage_registry

    return exports(storage_registry, "StorageRegistry")


def register(services):
    services.interface("storage", _storage)
    services.interface("storage_registry", _storage_registry)
