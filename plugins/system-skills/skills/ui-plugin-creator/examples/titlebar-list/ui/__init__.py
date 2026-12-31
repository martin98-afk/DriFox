# -*- coding: utf-8 -*-
"""Meeting-notes titlebar list example."""

import sys

from loguru import logger

_PLUGIN_NAME = "meeting-notes-example"
_TAB_ID = _PLUGIN_NAME


def register_ui(registry) -> None:
    """Register the persistent tab and its custom list view."""
    prefix = "ui_plugin_meeting_notes_example."
    for module_name in [name for name in sys.modules if name.startswith(prefix)]:
        del sys.modules[module_name]

    from .meeting_notes_list import MeetingNotesList

    registry["ui.slots"](
        "register",
        slot="titlebar:list",
        entry_id=_TAB_ID,
        label="\u4f1a\u8bae\u7eaa\u8981",
        widget_factory=lambda parent, context: MeetingNotesList(parent, context),
    )
    logger.info("[meeting-notes-example] Titlebar list registered")
