"""Optional application presentation service; no UI imports or authority."""
from .presentation import presentation


def register_services(pool):
    pool.provide("service.system-team:presentation", presentation)
