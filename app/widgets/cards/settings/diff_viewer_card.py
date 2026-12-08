"""全局卡片中的差异报告和工具参数预览。"""

from pathlib import Path

from app.widgets.cards.settings.base_settings_card import BaseSettingsCard
from app.widgets.diff_review_tab import DiffReviewView


class DiffViewerCard(BaseSettingsCard):
    """内嵌差异对比卡片，用法类似系统设置面板覆盖右侧对话区域"""

    def __init__(self, parent=None):
        super().__init__("文件差异对比", icon_svg="差异对比", parent=parent)
        self.setMinimumHeight(200)
        self.set_height_mode("proportional")
        self._webview = DiffReviewView(self, Path.cwd(), review=False)
        self.content_layout.addWidget(self._webview, 1)

    def load_html(self, html_content: str, title: str = "文件差异对比"):
        """加载差异 HTML 并更新卡片标题

        Args:
            html_content: DiffHtmlGenerator 生成的完整 HTML 报告
            title: 卡片标题
        """
        self.set_title_text(title)
        self._webview.load_report(html_content)

    def clear(self):
        self._webview.clear()
