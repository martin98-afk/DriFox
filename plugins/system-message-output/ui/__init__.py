from drifox_zero.sdk import caps_for

from .compact import CSS, grouped_runs
from .focus import execution_groups, execution_label
from .settings import OutputSettingsCard
from .summary import describe

NAME = 'system-message-output'


def _cap(name):
    return caps_for(name, plugin=NAME, surface='ui')


def register_ui(registry):
    state = {'id': None}

    def current():
        if state['id'] is None:
            read = _cap('plugin.config.read')
            value = read('mode_id') if read else None
            if value:
                state['id'] = value
            else:
                legacy = _cap('config.read')
                value = 'original' if legacy and not legacy('ui_compact_tool_area', True) else 'focus-summary'
                choose(value)
                return value
        return state['id']

    def choose(mode_id):
        write = _cap('plugin.config.write')
        if write and write('mode_id', mode_id):
            state['id'] = mode_id
            return True
        return False

    class SettingsCard(OutputSettingsCard):
        def __init__(self, parent=None):
            super().__init__(registry.output_mode_choices, current, choose, parent)

    registry["ui.slots"](
        "register",
        slot="message:output",
        entry_id='compact',
        name='简洁',
        description='按正文分组折叠思考与工具，单独标出失败次数。',
        groups=grouped_runs,
        css=CSS,
        summary=describe,
    )
    registry["ui.slots"](
        "register",
        slot="message:output",
        entry_id="focus-summary",
        name="聚焦总结",
        description="生成时与简洁模式一致，结束后收起过程，保留总结和 Stop 续轮正文。",
        streaming_layout="compact",
        plan=execution_groups,
        css=CSS,
        summary=execution_label,
    )
    registry["ui.slots"]("register", slot="module", entry_id='message_output_selection', factory=current)
    registry["ui.slots"](
        "register",
        slot="settings:plugins",
        entry_id='stream_output_modes',
        title='流式输出方式',
        widget_class=SettingsCard,
        priority=20,
        metadata={
                                        'description': '选择下一条消息使用的输出方式',
                                        'search_items': lambda: [
                                            {'key': 'mode_id', 'path': ['输出方式']},
                                            *({'key': mid, 'path': ['输出方式', label]}
                                              for mid, label, _ in registry.output_mode_choices()),
                                        ],
                                    },
    )
