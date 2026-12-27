from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QCompleter

from ..qt.controls import EditableComboBox
from ..utils.design_tokens import Colors, set_style_sheet_if_changed

MAX_COMBO_VISIBLE_ITEMS = 15  # 下拉框最大同时显示数量


class SearchableEditableComboBox(EditableComboBox):
    def __init__(self, parent=None, max_visible_items: int = MAX_COMBO_VISIBLE_ITEMS):
        super().__init__(parent)
        self._max_visible_items = max_visible_items

        # 1. 使用私有变量名 _search_completer，避免覆盖基类的 completer() 方法
        self._search_completer = QCompleter(self)

        # 设置匹配模式为：包含匹配
        self._search_completer.setFilterMode(Qt.MatchContains)
        # 设置补全模式：弹出列表
        self._search_completer.setCompletionMode(QCompleter.PopupCompletion)
        self._search_completer.setCaseSensitivity(Qt.CaseInsensitive)

        # 2. 使用标准的 setCompleter 方法注册
        self.setCompleter(self._search_completer)

        # 补全列表是独立窗口，单独复用下拉菜单样式。
        self._search_completer.popup().setUniformItemSizes(True)
        self._search_completer.popup().setStyleSheet(self._popup_style(Colors))

        # 顺序以 Qt 模型为准，另存集合供增量去重
        self._item_texts = []
        self._seen_texts = set()
        # 补全器直接读下拉列表，避免每插入一项都复制并重置整份候选。
        self._search_completer.setModel(self.model())

        # 限制下拉列表同时显示的最大项数
        try:
            self.setMaxVisibleItems(self._max_visible_items)
        except Exception:
            pass

    def _sync_style(self):
        super()._sync_style()
        if hasattr(self, "_search_completer"):
            set_style_sheet_if_changed(self._search_completer.popup(), self._popup_style(Colors))

    def refresh_style(self):
        self._sync_style()

    def addItem(self, text: str, icon=None, userData=None):
        """重写单条添加：去重（基类 addItem 不查重，重复调用会产生重复菜单项）"""
        if text in self._seen_texts:
            return
        super().addItem(text, icon, userData)
        self._item_texts.append(text)
        self._seen_texts.add(text)

    def addItems(self, texts):
        """保留首次出现顺序，批量插入只触发一次模型通知。"""
        new = [text for text in dict.fromkeys(texts) if text not in self._seen_texts]
        if new:
            super().addItems(new)
            self._item_texts.extend(new)
            self._seen_texts.update(new)

    def clear(self):
        """重写清空方法"""
        super().clear()
        self._item_texts.clear()
        self._seen_texts.clear()
        self.setText("")

    def get_all_models(self):
        """获取当前模型列表中的所有模型名称"""
        models = []
        for i in range(self.count()):
            text = self.itemText(i)
            if text:
                models.append(text)
        return models
