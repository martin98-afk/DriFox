# 原生 PyQt5 插件界面

新建和迁移都使用 PyQt5、DriFox SDK。禁止 QFW（QFluentWidgets）全系列，包括换包名、延迟导入、回退分支、私有副本、安装脚本及二次封装。保留用户现有布局、输入、焦点、快捷键和数据。先移除旧依赖与样式补丁，再按功能选控件。不要复制宿主内部模块。

| 需要 | 选用的公开接口 |
|---|---|
| 简单字段、开关、密码 | 清单 `config_schema` 生成设置卡，复杂联动才用 `settings:<section>` |
| 表单、确认和遮罩 | `FormDialog`，内容加到 `viewLayout`，按钮为 `yesButton` 和 `cancelButton` |
| 菜单与动作 | `CheckableMenu(parent)`、`Action(text, menu)`，按需 `setCheckable(True)` |
| 输入与选择 | `LineEdit`、`PasswordLineEdit`、`ComboBox`、`EditableComboBox`、`SwitchButton` |
| 标题、文本与图标 | `StrongBodyLabel`、`BodyLabel`、`AppIcon`、`IconWidget` |
| 按钮 | `PrimaryPushButton`、`PushButton`、`TransparentToolButton` |
| 滚动与布局 | `ScrollArea`、`FlowLayout` 或 PyQt5 布局，避免嵌套滚轮处理 |
| 主题 | `isDarkTheme()`、`on_theme_changed(绑定槽)`。按组件上下文刷新颜色，销毁时解除自建订阅 |
| 网页 | SDK `WebView`（Servo）与 `QWebChannel`，加载 `templates-webui.md` |

控件多为 provisional。查 `plugin-creator/references/sdk-provisional.md` 和目标版本导出，缺少时使用等效 PyQt5 控件或声明经实测的最低版本。不要依赖控件的私有成员。

## 原生设置卡与表单示例

在 `ui/settings.py` 中定义界面。这里只演示本次打开时的状态，持久化时声明并使用 `plugin.config.read` 和 `plugin.config.write`，字段名与清单一致。

```python
from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtWidgets import QDialog
from drifox_zero.sdk import AppIcon, BodyLabel, ExpandSettingCard, FormDialog, LineEdit, PushButton


class AliasCard(ExpandSettingCard):
    def __init__(self, parent=None):
        super().__init__(AppIcon.SETTING, "显示名称", parent=parent)
        self._alias = ""
        self.label = BodyLabel("未设置", self.view)
        self.label.setTextFormat(Qt.PlainText)
        self.viewLayout.addWidget(self.label)
        edit = PushButton("编辑", self)
        edit.clicked.connect(self.edit_alias)
        self.addWidget(edit)

    def edit_alias(self):
        dialog = FormDialog(self.window())
        field = LineEdit(dialog.widget)
        field.setText(self._alias)
        field.returnPressed.connect(dialog.accept)
        dialog.viewLayout.addWidget(field)
        QTimer.singleShot(0, field.setFocus)
        if dialog.exec_() == QDialog.Accepted:
            self._alias = field.text().strip()
            self.label.setText(self._alias or "未设置")
        dialog.deleteLater()
```

入口 `ui/__init__.py` 中延迟导入。清单声明 `components.ui`，示例名换成清单里的真实名称。

```python
def register_ui(registry):
    from .settings import AliasCard

    registry["ui.slots"](
        "register",
        slot="settings:plugins",
        entry_id="alias-example-config",
        title="显示名称",
        widget_class=AliasCard,
        priority=1,
    )
```

## 验收

- 检查源码、清单、依赖文件、安装脚本、内嵌目录及发布包。执行 `python ../plugin-creator/scripts/check_plugin_imports.py <插件目录>`。静态扫描只识别可见依赖，还要核对间接依赖，使用干净环境验证加载。
- 在宿主注册并构造控件，检查主题切换、窄屏、缩放、键盘操作、对话框确认与取消、卡片展开收起、卸载重载。配置回显时阻断保存信号，禁止将密码或令牌写入日志。
- 测试使用 Qt offscreen 隔离。离屏构造与注册无法证明实际桌面观感、硬件滚动或合成表现，交付时区分验证范围。
