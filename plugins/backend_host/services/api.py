"""Explicit desktop process lifecycle surface."""


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module("desktop_lifecycle", ".desktop_lifecycle", "start", "storage_ready", "flush", "stop")
