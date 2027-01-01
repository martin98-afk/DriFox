"""存储引擎契约和选择器。"""


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module(
        "storage",
        "..contracts.storage",
        "SessionBranchSaveCapability",
        "SessionBulkFullReadCapability",
        "SessionBulkGetCapability",
        "SessionChangeCapability",
        "SessionFullReadCapability",
        "SessionHeaderCapability",
        "SessionSearchCapability",
        "SessionStorageEngine",
        "SessionStreamCapability",
        "SessionWindowCapability",
        "SessionUsageReadCapability",
    )
    publish_module("storage_registry", "..registries.storage_registry", "StorageRegistry")
