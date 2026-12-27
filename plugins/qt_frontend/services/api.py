"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""

from drifox_zero.application import exports


def _tab_manager(*args, **kwargs):
    from ..widgets.tab_manager_window import TabManagerWindow

    return TabManagerWindow.get_instance(*args, **kwargs)


def _tray(*args, **kwargs):
    from ..tray_manager import TrayManager

    return TrayManager.get_instance(*args, **kwargs)


def _webviews(*args, **kwargs):
    from ..widgets.webview_pool import WebViewPool

    return WebViewPool.get_instance(*args, **kwargs)


def _app_icons():
    from ..utils import app_icon

    return exports(app_icon, "AppIcon")


def _appearance():
    from ..utils import appearance

    return exports(appearance, "get_font_family_css", "get_icon", "get_unified_font", "load_icon_resources")


def _base_settings_card():
    from ..widgets.cards.settings import base_settings_card

    return exports(base_settings_card, "BaseSettingsCard")


def _frontend_binding():
    from ..capabilities import frontend_binding

    return exports(frontend_binding, "register_chat_frontend")


def _blocks():
    from ..widgets.render import blocks

    return exports(blocks, "RenderCtx")


def _bounded_caches():
    from ..widgets import _bounded_caches

    return exports(_bounded_caches, BoundedLRUCache="_BoundedLRUCache")


def _card_manager():
    from ..widgets.cards import card_manager

    return exports(card_manager, "CardManager", "ContainerType")


def _card_render_core():
    from ..widgets import card_render_core

    return exports(card_render_core, "clear_global_render_cache", "get_pygments_css")


def _cards():
    from ..qt import cards

    return exports(cards, "CardSeparator", "CardWidget", "ExpandSettingCard", "SimpleCardWidget")


def _chat_window():
    from .. import main_widget

    return exports(main_widget, "OpenAIChatToolWindow")


def _choice_list():
    from ..widgets import choice_list

    return exports(choice_list, "ChoiceList", "ChoiceSearch")


def _color_parse():
    from ..utils import color_parse

    return exports(color_parse, "parse_color")


def _common_dialogs():
    from ..widgets import common_dialogs

    return exports(common_dialogs, "ConfirmDialog", "SingleInputDialog")


def _composer_buttons():
    from ..widgets import composer_buttons

    return exports(composer_buttons, "HoverMotion")


def _configuration():
    from ..qt import config

    return exports(
        config,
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


def _controls():
    from ..qt import controls

    return exports(
        controls,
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


def _custom_title_bar():
    from ..widgets import custom_title_bar

    return exports(custom_title_bar, "CustomTabButton")


def _design_tokens():
    from ..utils import design_tokens

    return exports(
        design_tokens,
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


def _dialogs():
    from ..qt import dialogs

    return exports(dialogs, "FormDialog", "MaskDialogBase")


def _diff_html():
    from ..utils import diff_html

    return exports(diff_html, "DiffHtmlGenerator")


def _diff_report_task():
    from ..widgets import diff_report_task

    return exports(diff_report_task, "DiffReportQueue")


def _dispatch():
    from ..capabilities import ui_bridge

    return exports(ui_bridge, "preheat_main_thread_dispatcher", dispatch="_dispatch")


def _elided_label():
    from ..widgets import elided_label

    return exports(elided_label, ElidedLabel="_ElidedLabel")


def _entries():
    from .. import ui_plugin_registry

    return exports(ui_plugin_registry, "UIPluginRegistry", "load_ui_command_shortcuts", "save_ui_command_shortcut")


def _file_undo_review():
    from ..widgets import file_undo_review

    return exports(file_undo_review, "FileUndoReview", file_state="_file_state")


def _flow_layout():
    from ..widgets import flow_layout

    return exports(flow_layout, "FlowLayout")


def _global_card_controller():
    from ..widgets.cards import global_card_controller

    return exports(global_card_controller, "get_global_card_controller")


def _hook_setting_card():
    from ..widgets.cards.settings import hook_setting_card

    return exports(hook_setting_card, "HOOK_EVENT_DISPLAY_NAMES", "HOOK_EVENT_ORDER", "hook_effective_command")


def _hover_style_guard():
    from ..widgets import hover_style_guard

    return exports(hover_style_guard, "style_if_changed")


def _icon():
    from ..qt import icon

    return exports(icon, "IconWidget", "ThemeIcon")


def _info_bar():
    from ..qt import info_bar

    return exports(info_bar, "InfoBar", "InfoBarIcon", "InfoBarPosition")


def _inline_disclosure():
    from ..widgets import inline_disclosure

    return exports(inline_disclosure, "DisclosureButton", "DisclosureMotion", "InlinePanelHeader")


def _inline_panel_style():
    from ..widgets import inline_panel_style

    return exports(inline_panel_style, "InlinePanelStyle")


def _input_context():
    from ..utils import input_context

    return exports(input_context, "create_context")


def _llm_settings_card():
    from ..widgets.cards.settings import llm_settings_card

    return exports(
        llm_settings_card, "CapabilityActions", HookListBridge="_HookListBridge", McpListBridge="_McpListBridge"
    )


def _mcp_confirm_bar():
    from ..widgets import mcp_confirm_bar

    return exports(mcp_confirm_bar, "ask_mcp_launch", "notify_connection_failure")


def _menus():
    from ..qt import menus

    return exports(menus, "Action", "CheckableMenu")


def _message_bubble():
    from ..widgets.modules import message_bubble

    return exports(message_bubble, "ensure_bubble_contrast")


def _message_card():
    from ..widgets import message_card

    return exports(message_card, "MessageCard", render_tool_block_content="_render_tool_block_content")


def _message_render():
    from ..widgets.render import message_render

    return exports(message_render, "render_message")


def _model_picker():
    from ..widgets.cards.settings import model_picker

    return exports(model_picker, "ModelPickerRow", "build_model_tree")


def _motion():
    from ..utils import motion

    return exports(motion, "LoopTimer", "retarget")


def _notification_sounds():
    from ..utils import notification_sounds

    return exports(notification_sounds, "NOTIFICATION_SOUNDS")


def _config_form():
    from ..widgets.cards.settings import plugin_config_form

    return exports(plugin_config_form, "PluginConfigForm")


def _plugin_config_card():
    from ..widgets.cards.settings import plugin_config_card

    return exports(plugin_config_card, "make_card_class")


def _plugin_webview():
    from ..widgets import plugin_webview

    return exports(plugin_webview, "WebView")


def _project_tray():
    from ..widgets import project_tray

    return exports(project_tray, "add_tray_actions", "position_tray_menu")


def _provider_edit_card():
    from ..widgets.cards.settings import provider_edit_card

    return exports(provider_edit_card, "fetch_provider_models")


def _provider_ui_meta():
    from ..utils import provider_ui_meta

    return exports(provider_ui_meta, "get_family")


def _render_env():
    from ..utils import render_env

    return exports(render_env, "restart_render_env")


def _agent_quote():
    from ..widgets import agent_quote

    return exports(agent_quote, "render_agent_quote")


def _render_helpers():
    from ..widgets import render_helpers

    return exports(
        render_helpers,
        "invalidate_render_caches",
        "qrc_icon_data_uri",
        render_diff_preview="_render_diff_preview",
        summarize_diff="_summarize_diff",
        unescape_newlines="_unescape_newlines",
    )


def _scroll_tuning():
    from ..utils import scroll_tuning

    return exports(scroll_tuning, "install_fast_wheel")


def _servo_channel():
    from ..widgets import servo_channel

    return exports(servo_channel, "LocalDocumentTransport")


def _servo_view():
    from ..widgets import servo_view

    return exports(servo_view, "ServoView", "browser_servo_owner", "plugin_servo_owner")


def _square_avatar():
    from ..widgets import square_avatar

    return exports(square_avatar, SquareAvatar="_SquareAvatar")


def _status_dot():
    from ..widgets import status_dot

    return exports(status_dot, "StatusDot")


def _sub_agent_compact_widget():
    from ..widgets.cards.floating import sub_agent_compact_widget

    return exports(sub_agent_compact_widget, RotatingIcon="_RotatingIcon")


def _tab_panel():
    from ..widgets import tab_panel

    return exports(tab_panel, stable_text_hue="_stable_text_hue")


def _tabs():
    from ..widgets import tab_manager_window

    return exports(tab_manager_window, "CHAT_TAB_ID", "TabManagerWindow")


def _team_widgets():
    from ..widgets import team_member_tray

    return exports(team_member_tray, "Member", "TeamMemberTray")


def _theme():
    from ..utils import theme_manager

    return exports(theme_manager, "is_light_theme", "theme_manager")


def _theme_mode():
    from ..utils import theme_mode

    return exports(theme_mode, "apply_light", "begin_sync_apply", "effective_light", "end_sync_apply")


def _theme_style():
    from ..utils import theme_style

    return exports(theme_style, "bind_theme_qss", "replay_theme_qss")


def _title_drag():
    from ..widgets import title_drag

    return exports(title_drag, "install_title_drag")


def _ui_module():
    from ..contracts import ui_module

    return exports(ui_module, "UIModule")


def _ui_page():
    from ..contracts import ui_page

    return exports(ui_page, "WorkspacePageInfo")


def _ui_helpers():
    from ..widgets import ui_helpers

    return exports(
        ui_helpers,
        "collect_operations_for_round",
        "collect_tool_call_ids",
        "generate_multi_file_diff_html",
        "get_round_message_indices",
        "is_session_empty",
        "normalize_lines",
        "show_diff_viewer",
    )


def _web_channel_client():
    from ..utils import web_channel_client

    return exports(web_channel_client, "web_channel_script")


def _web_settings_page():
    from ..widgets.cards.settings import web_settings_page

    return exports(web_settings_page, "SettingsWebPage", document="_document")


def _window_services():
    from .. import window_services

    return exports(window_services, "get_window_services")


def _windows():
    from .. import window_registry

    return exports(window_registry, "alive_window_instances")


def _workbench_helpers():
    from ..widgets import _workbench_helpers

    return exports(_workbench_helpers, EmptyHint="_EmptyHint", SectionHeader="_SectionHeader")


def _workspace_selector():
    from ..widgets import workspace_selector

    return exports(workspace_selector, "WorkspaceSelector")


def _restart():
    from ..utils import app_restart

    return exports(app_restart, "restart_application")


def _frontend_plugins():
    from .. import frontend

    return exports(frontend, "available", "load", "loaded", "reload", "unload", "release", "refresh_launcher", "settings_registered", "register_settings", "remove_settings")


def _frontend_appearance():
    from .. import frontend

    return exports(frontend, "themes", "light_mode", "reload_themes", "refresh_fonts", "refresh_theme")


def _frontend_sync():
    from .. import frontend

    return exports(frontend, "sync_directory", "sync_directories", "sync_files")


def register(services):
    services.interface("frontend_sync", _frontend_sync)
    services.interface("frontend_appearance", _frontend_appearance)
    services.interface("frontend_plugins", _frontend_plugins)
    services.interface("restart", _restart)
    services.provide("tab_manager", _tab_manager)
    services.provide("tray", _tray)
    services.provide("webviews", _webviews)
    services.interface("app_icons", _app_icons)
    services.interface("appearance", _appearance)
    services.interface("base_settings_card", _base_settings_card)
    services.interface("frontend_binding", _frontend_binding)
    services.interface("blocks", _blocks)
    services.interface("bounded_caches", _bounded_caches)
    services.interface("card_manager", _card_manager)
    services.interface("card_render_core", _card_render_core)
    services.interface("cards", _cards)
    services.interface("chat_window", _chat_window)
    services.interface("choice_list", _choice_list)
    services.interface("color_parse", _color_parse)
    services.interface("common_dialogs", _common_dialogs)
    services.interface("composer_buttons", _composer_buttons)
    services.interface("configuration", _configuration)
    services.interface("controls", _controls)
    services.interface("custom_title_bar", _custom_title_bar)
    services.interface("design_tokens", _design_tokens)
    services.interface("dialogs", _dialogs)
    services.interface("diff_html", _diff_html)
    services.interface("diff_report_task", _diff_report_task)
    services.interface("dispatch", _dispatch)
    services.interface("elided_label", _elided_label)
    services.interface("entries", _entries)
    services.interface("file_undo_review", _file_undo_review)
    services.interface("flow_layout", _flow_layout)
    services.interface("global_card_controller", _global_card_controller)
    services.interface("hook_setting_card", _hook_setting_card)
    services.interface("hover_style_guard", _hover_style_guard)
    services.interface("icon", _icon)
    services.interface("info_bar", _info_bar)
    services.interface("inline_disclosure", _inline_disclosure)
    services.interface("inline_panel_style", _inline_panel_style)
    services.interface("input_context", _input_context)
    services.interface("llm_settings_card", _llm_settings_card)
    services.interface("mcp_confirm_bar", _mcp_confirm_bar)
    services.interface("menus", _menus)
    services.interface("message_bubble", _message_bubble)
    services.interface("message_card", _message_card)
    services.interface("message_render", _message_render)
    services.interface("model_picker", _model_picker)
    services.interface("motion", _motion)
    services.interface("notification_sounds", _notification_sounds)
    services.interface("config_form", _config_form)
    services.interface("plugin_config_card", _plugin_config_card)
    services.interface("plugin_webview", _plugin_webview)
    services.interface("project_tray", _project_tray)
    services.interface("provider_edit_card", _provider_edit_card)
    services.interface("provider_ui_meta", _provider_ui_meta)
    services.interface("render_env", _render_env)
    services.interface("agent_quote", _agent_quote)
    services.interface("render_helpers", _render_helpers)
    services.interface("scroll_tuning", _scroll_tuning)
    services.interface("servo_channel", _servo_channel)
    services.interface("servo_view", _servo_view)
    services.interface("square_avatar", _square_avatar)
    services.interface("status_dot", _status_dot)
    services.interface("sub_agent_compact_widget", _sub_agent_compact_widget)
    services.interface("tab_panel", _tab_panel)
    services.interface("tabs", _tabs)
    services.interface("team_widgets", _team_widgets)
    services.interface("theme", _theme)
    services.interface("theme_mode", _theme_mode)
    services.interface("theme_style", _theme_style)
    services.interface("title_drag", _title_drag)
    services.interface("ui_helpers", _ui_helpers)
    services.interface("ui_module", _ui_module)
    services.interface("ui_page", _ui_page)
    services.interface("web_channel_client", _web_channel_client)
    services.interface("web_settings_page", _web_settings_page)
    services.interface("window_services", _window_services)
    services.interface("windows", _windows)
    services.interface("workbench_helpers", _workbench_helpers)
    services.interface("workspace_selector", _workspace_selector)
