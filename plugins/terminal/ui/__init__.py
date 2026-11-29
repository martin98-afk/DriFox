"""右侧工作台终端插件。"""


def register_ui(registry):
    from .page import TerminalPage

    registry.register_workbench_tab(
        plugin_name="terminal",
        page_id="terminal",
        label="终端",
        widget_class=TerminalPage,
        metadata={"order_hint": 30},
    )
