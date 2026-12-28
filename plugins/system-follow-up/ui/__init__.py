"""追问推荐插件。"""

from .generator import Controller

_controller = None


def register_ui(registry):
    global _controller
    if _controller is None:
        controller = Controller()
        controller.start()
        _controller = controller


def unload_ui(registry):
    global _controller
    if _controller is not None:
        _controller.stop()
        _controller = None
