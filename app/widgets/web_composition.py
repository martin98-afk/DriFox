"""透明网页遇到多个 Qt 浮层时，共享合成顺序的恢复时机。"""

import shiboken6 as sip
from PySide6.QtCore import Qt


def hold_web_surface(surface, owner) -> bool:
    if surface is None:
        return False
    owners = getattr(surface, "_stacking_owners", None)
    if owners is None:
        if not surface.testAttribute(Qt.WA_AlwaysStackOnTop):
            return False
        surface._stacking_owners = owners = set()
        surface.setAttribute(Qt.WA_AlwaysStackOnTop, False)
    owners.add(id(owner))
    return True


def release_web_surface(surface, owner) -> None:
    if surface is None or not sip.isValid(surface):
        return
    owners = getattr(surface, "_stacking_owners", None)
    if owners is not None:
        owners.discard(id(owner))
        if not owners:
            del surface._stacking_owners
            surface.setAttribute(Qt.WA_AlwaysStackOnTop, True)
