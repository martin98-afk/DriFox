"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""


def _tab_manager(*args, **kwargs):
    from ..widgets.tab_manager_window import TabManagerWindow

    return TabManagerWindow.get_instance(*args, **kwargs)


def _tray(*args, **kwargs):
    from ..tray_manager import TrayManager

    return TrayManager.get_instance(*args, **kwargs)


def _webviews(*args, **kwargs):
    from ..widgets.webview_pool import WebViewPool

    return WebViewPool.get_instance(*args, **kwargs)


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module("frontend_sync", "..frontend", "sync_directory", "sync_directories", "sync_files")
    publish_module(
        "frontend_appearance",
        "..frontend",
        "themes",
        "light_mode",
        "reload_themes",
        "refresh_fonts",
        "refresh_theme",
        "clear_render_caches",
    )
    publish_module(
        "frontend_plugins",
        "..frontend",
        "available",
        "load",
        "loaded",
        "reload",
        "unload",
        "release",
        "refresh_launcher",
        "settings_registered",
        "register_settings",
        "remove_settings",
    )
    publish_module("restart", "..utils.app_restart", "restart_application")
    services.provide("tab_manager", _tab_manager)
    services.provide("tray", _tray)
    services.provide("webviews", _webviews)
    publish_module("app_icons", "..utils.app_icon", "AppIcon")
    publish_module(
        "appearance", "..utils.appearance", "get_font_family_css", "get_icon", "get_unified_font", "load_icon_resources"
    )
    publish_module("base_settings_card", "..widgets.cards.settings.base_settings_card", "BaseSettingsCard")
    publish_module("frontend_binding", "..capabilities.frontend_binding", "register_chat_frontend")
    publish_module("blocks", "..widgets.render.blocks", "RenderCtx")
    publish_module("bounded_caches", "..widgets._bounded_caches", BoundedLRUCache="_BoundedLRUCache")
    publish_module("card_manager", "..widgets.cards.card_manager", "CardManager", "ContainerType")
    publish_module("card_render_core", "..widgets.card_render_core", "clear_global_render_cache", "get_pygments_css")
    publish_module("cards", "..qt.cards", "CardSeparator", "CardWidget", "ExpandSettingCard", "SimpleCardWidget")
    publish_module("chat_window", "..main_widget", "OpenAIChatToolWindow")
    publish_module("choice_list", "..widgets.choice_list", "ChoiceList", "ChoiceSearch")
    publish_module("color_parse", "..utils.color_parse", "parse_color")
    publish_module("common_dialogs", "..widgets.common_dialogs", "ConfirmDialog", "SingleInputDialog")
    publish_module("composer_buttons", "..widgets.composer_buttons", "HoverMotion")
    publish_module(
        "configuration",
        "..qt.config",
        "BoolValidator",
        "ConfigItem",
        "ConfigSerializer",
        "ConfigValidator",
        "OptionsConfigItem",
        "OptionsValidator",
        "QConfig",
        "RangeConfigItem",
        "RangeValidator",
        "isDarkTheme",
        "on_theme_changed",
        "qconfig",
    )
    publish_module(
        "controls",
        "..qt.controls",
        "BodyLabel",
        "CaptionLabel",
        "CheckBox",
        "ComboBox",
        "EditableComboBox",
        "HyperlinkButton",
        "IndeterminateProgressBar",
        "IndeterminateProgressRing",
        "LineEdit",
        "PasswordLineEdit",
        "PrimaryPushButton",
        "PushButton",
        "RadioButton",
        "ScrollArea",
        "SearchLineEdit",
        "SegmentedWidget",
        "SingleDirectionScrollArea",
        "SpinBox",
        "StrongBodyLabel",
        "SwitchButton",
        "TextEdit",
        "TextLabel",
        "ToolButton",
        "TransparentPushButton",
        "TransparentToolButton",
        "refresh_field_styles",
    )
    publish_module("custom_title_bar", "..widgets.custom_title_bar", "CustomTabButton")
    publish_module(
        "design_tokens",
        "..utils.design_tokens",
        "Animations",
        "BorderRadius",
        "Colors",
        "ControlMetrics",
        "Shadows",
        "apply_font_size_to_widget",
        "card_container_surface_color",
        "chat_font_family",
        "font_size_css",
        "get_ui_font_size",
        "get_unified_scrollbar_style",
        "make_card_content_opaque",
        "opaque_surface_color",
        "qcolor_from_token",
        "readable_text_on",
        "scale_font_size",
        "scale_icon_size",
        get_global_font="_get_global_font",
        rgba_to_qcolor="_rgba_to_qcolor",
    )
    publish_module("dialogs", "..qt.dialogs", "FormDialog", "MaskDialogBase")
    publish_module("diff_html", "..utils.diff_html", "DiffHtmlGenerator")
    publish_module("diff_report_task", "..widgets.diff_report_task", "DiffReportQueue")
    publish_module("dispatch", "..capabilities.ui_bridge", "preheat_main_thread_dispatcher", dispatch="_dispatch")
    publish_module("elided_label", "..widgets.elided_label", ElidedLabel="_ElidedLabel")
    publish_module("entries", "..frontend", "view_controls")
    publish_module("file_undo_review", "..widgets.file_undo_review", "FileUndoReview", file_state="_file_state")
    publish_module("flow_layout", "..widgets.flow_layout", "FlowLayout")
    publish_module("global_card_controller", "..widgets.cards.global_card_controller", "get_global_card_controller")
    publish_module(
        "hook_setting_card",
        "..widgets.cards.settings.hook_setting_card",
        "HOOK_EVENT_DISPLAY_NAMES",
        "HOOK_EVENT_ORDER",
        "hook_effective_command",
    )
    publish_module("hover_style_guard", "..widgets.hover_style_guard", "style_if_changed")
    publish_module("icon", "..qt.icon", "IconWidget", "ThemeIcon")
    publish_module("info_bar", "..qt.info_bar", "InfoBar", "InfoBarIcon", "InfoBarPosition")
    publish_module(
        "inline_disclosure", "..widgets.inline_disclosure", "DisclosureButton", "DisclosureMotion", "InlinePanelHeader"
    )
    publish_module("inline_panel_style", "..widgets.inline_panel_style", "InlinePanelStyle")
    publish_module("input_context", "..utils.input_context", "create_context")
    publish_module(
        "llm_settings_card",
        "..widgets.cards.settings.llm_settings_card",
        "CapabilityActions",
        HookListBridge="_HookListBridge",
        McpListBridge="_McpListBridge",
    )
    publish_module("mcp_confirm_bar", "..widgets.mcp_confirm_bar", "ask_mcp_launch", "notify_connection_failure")
    publish_module("menus", "..qt.menus", "Action", "CheckableMenu")
    publish_module("message_bubble", "..widgets.modules.message_bubble", "ensure_bubble_contrast")
    publish_module(
        "message_card", "..widgets.message_card", "MessageCard", render_tool_block_content="_render_tool_block_content"
    )
    publish_module("message_render", "..widgets.render.message_render", "render_message")
    publish_module("model_picker", "..widgets.cards.settings.model_picker", "ModelPickerRow", "build_model_tree")
    publish_module("motion", "..utils.motion", "LoopTimer", "retarget")
    publish_module("notification_sounds", "..utils.notification_sounds", "NOTIFICATION_SOUNDS")
    publish_module("config_form", "..widgets.cards.settings.plugin_config_form", "PluginConfigForm")
    publish_module("plugin_config_card", "..widgets.cards.settings.plugin_config_card", "make_card_class")
    publish_module("plugin_webview", "..widgets.plugin_webview", "WebView")
    publish_module("project_tray", "..widgets.project_tray", "add_tray_actions", "position_tray_menu")
    publish_module("provider_edit_card", "..widgets.cards.settings.provider_edit_card", "fetch_provider_models")
    publish_module("provider_ui_meta", "..utils.provider_ui_meta", "get_family")
    publish_module("render_env", "..utils.render_env", "restart_render_env")
    publish_module("agent_quote", "..widgets.agent_quote", "render_agent_quote")
    publish_module(
        "render_helpers",
        "..widgets.render_helpers",
        "invalidate_render_caches",
        "qrc_icon_data_uri",
        render_diff_preview="_render_diff_preview",
        summarize_diff="_summarize_diff",
        unescape_newlines="_unescape_newlines",
    )
    publish_module("scroll_tuning", "..utils.scroll_tuning", "install_fast_wheel")
    publish_module("servo_channel", "..widgets.servo_channel", "LocalDocumentTransport")
    publish_module("servo_view", "..widgets.servo_view", "ServoView", "browser_servo_owner", "plugin_servo_owner")
    publish_module("square_avatar", "..widgets.square_avatar", SquareAvatar="_SquareAvatar")
    publish_module("status_dot", "..widgets.status_dot", "StatusDot")
    publish_module(
        "sub_agent_compact_widget", "..widgets.cards.floating.sub_agent_compact_widget", RotatingIcon="_RotatingIcon"
    )
    publish_module("tab_panel", "..widgets.tab_panel", stable_text_hue="_stable_text_hue")
    publish_module("tabs", "..widgets.tab_manager_window", "CHAT_TAB_ID", "TabManagerWindow")
    publish_module("team_widgets", "..widgets.team_member_tray", "Member", "TeamMemberTray")
    publish_module("theme", "..utils.theme_manager", "is_light_theme", "theme_manager")
    publish_module(
        "theme_mode",
        "..utils.theme_mode",
        "apply_light",
        "begin_sync_apply",
        "effective_light",
        "end_sync_apply",
        "sync_theme_preferences",
    )
    publish_module("theme_style", "..utils.theme_style", "bind_theme_qss", "replay_theme_qss")
    publish_module("title_drag", "..widgets.title_drag", "install_title_drag")
    publish_module(
        "ui_helpers",
        "..widgets.ui_helpers",
        "collect_operations_for_round",
        "collect_tool_call_ids",
        "generate_multi_file_diff_html",
        "get_round_message_indices",
        "is_session_empty",
        "normalize_lines",
        "show_diff_viewer",
    )
    publish_module("ui_module", "..contracts.ui_module", "UIModule")
    publish_module("ui_page", "..contracts.ui_page", "WorkspacePageInfo")
    publish_module("web_channel_client", "..utils.web_channel_client", "web_channel_script")
    publish_module(
        "web_settings_page", "..widgets.cards.settings.web_settings_page", "SettingsWebPage", document="_document"
    )
    publish_module("window_services", "..window_services", "get_window_services")
    publish_module("windows", "..window_registry", "alive_window_instances")
    publish_module(
        "workbench_helpers", "..widgets._workbench_helpers", EmptyHint="_EmptyHint", SectionHeader="_SectionHeader"
    )
    publish_module("workspace_selector", "..widgets.workspace_selector", "WorkspaceSelector")
