# Meeting Notes Titlebar List Example

This minimal UI plugin registers a persistent **Meeting Notes** titlebar tab and displays a plugin-owned list in the left conversation-list area. Selecting **Chat** returns to the native conversation list.

The meeting records are in-memory sample data. Replace `_SAMPLE_NOTES` and the row click handler with the storage and actions used by your plugin.

## Layout

```text
titlebar-list/
├── .drifox-plugin/plugin.json
└── ui/
    ├── __init__.py
    └── meeting_notes_list.py
```

## Try it

Copy this directory to `~/.drifox/plugins/meeting-notes-example/`, then restart DriFox. The **Meeting Notes** tab appears beside **Chat**. Selecting it replaces the conversation list and its **New Conversation** button. Collapsing the sidebar shows the first letter of each meeting. Selecting **Chat** restores the conversation list and button.

## Extension contract

`widget_factory(parent, context)` is called on first selection. The returned widget stays cached until plugin reload or unload. Context contains `tab_id`, `list_id`, `panel`, `main_widget`, `window_id`, `services`, and `capabilities`.
