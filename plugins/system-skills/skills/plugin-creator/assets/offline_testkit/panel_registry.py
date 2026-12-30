"""由 sync_offline_testkit.py 从宿主生成，用于测试内嵌面板的注册结果。"""
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass(frozen=True)
class CardInlinePanelInfo:
    """消息卡片内嵌面板注册信息

    内嵌面板挂在 assistant 气泡布局末尾（正文与内联槽位面板之后，页脚之前），
    与浮动卡的区别：无独立容器/标题/命令，生命周期跟随卡片，由宿主在「新卡出现」
    时迁卡（旧卡摘除、新卡接管）。

    Attributes:
        plugin_name: 所属插件名
        panel_id: 面板唯一 ID
        widget_class: QWidget 子类，构造签名为 ``widget_class(parent)``
        order: 同卡多面板时的排布顺序（升序；缺省 100）
        metadata: 附加元数据
        history_loader: 会话重载时的历史数据提供者（见 ``register_card_inline_panel``）
    """

    plugin_name: str
    panel_id: str
    widget_class: type
    order: int = 100
    metadata: Dict[str, Any] = field(default_factory=dict)
    history_loader: Optional[Callable[..., Any]] = None
    title: str = ""
    icon: str = ""


class PanelRegistry:
    def __init__(self, plugin='demo'):
        self.plugin = plugin
        self._card_inline_panels = {}

    def __getitem__(self, key):
        if key != 'ui.slots':
            raise KeyError(key)
        return self._slots

    def _slots(self, action, *, slot='', entry_id='', **kwargs):
        if action == 'list':
            return [{'id': 'message:inline', 'required': ['widget_class']}]
        if slot != 'message:inline' or not entry_id:
            raise ValueError(slot)
        if action == 'unregister':
            return self._card_inline_panels.pop(entry_id, None) is not None
        if action != 'register' or entry_id in self._card_inline_panels:
            raise ValueError(entry_id)
        self._add(self.plugin, entry_id, **kwargs)
        return True

    def _add(
        self,
        plugin_name: str,
        panel_id: str,
        widget_class: type,
        order: int = 100,
        metadata: Optional[Dict[str, Any]] = None,
        history_loader: Optional[Callable[..., Any]] = None,
        *,
        title: str = "",
        icon: str = "",
    ) -> None:
        """注册消息卡片内嵌面板（同 panel_id 后注册覆盖）。

        面板实例由 MessageCard 在 attach 时懒创建并缓存；同一卡片重复 attach 幂等。
        面板若定义 ``heightChanged`` 信号，宿主会自动接线到卡片高度锚定补偿
        （契约同 ``InlineTodoPanel``：必须报「实际占高」而非 sizeHint）。

        ``history_loader(batch, host) -> items``：会话重载时的历史数据通道。
        会话重载会把消息批次重渲成新卡，运行态投影（插件桥接层）此时没有数据；
        面板要能回看历史，只能从落库的 tool 消息侧重建——形如成果栏
        （``ToolResult.artifacts`` 随消息落库后由 ``render_batch_to_assistant_card``
        灌回卡片）。loader 返回非空列表时宿主会 ``ensure_inline_panel`` 并调用面板的
        ``restore_items(items)``；面板自带去重，重复渲染幂等。插件不实现该约定则
        历史卡上不出现该面板（运行态投影不受影响）。
        """
        self._card_inline_panels[panel_id] = CardInlinePanelInfo(
            plugin_name=plugin_name,
            panel_id=panel_id,
            widget_class=widget_class,
            order=order,
            metadata=metadata or {},
            history_loader=history_loader,
            title=title,
            icon=icon,
        )

    def get_card_inline_panel(self, panel_id: str) -> Optional[CardInlinePanelInfo]:
        """按 panel_id 取注册信息；未注册返回 None。"""
        return self._card_inline_panels.get(panel_id)

    def get_card_inline_panels(self) -> List[CardInlinePanelInfo]:
        """全部内嵌面板注册（order 升序）。"""
        return sorted(self._card_inline_panels.values(), key=lambda i: i.order)
