"""Desktop execution lifecycle: process activation, storage readiness and final commit.

The frontend decides when its UI is ready to start/close; backend_host owns the
execution connection and writer boundary. No database or process handle is returned.
"""


def start():
    from . import _activate_desktop

    return _activate_desktop()


def storage_ready():
    from ..dependencies import prepare_storage

    return prepare_storage()


def flush():
    # This is the exit barrier before the desktop releases its single-instance
    # lock. The execution process still owns the clean-shutdown marker.
    from ..dependencies import finish_storage

    return finish_storage()


def stop():
    from . import _stop_desktop

    return _stop_desktop()
