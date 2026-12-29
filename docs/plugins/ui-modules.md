# UI 模块级扩展（Phase F 二期）

> DriFox UI 灵活性三层模型的中间层——模块级（UIModule）。本文件覆盖 UIModule 契约、五个系统模块、`UIComposition.compose` 装配器，以及插件 override 指南。

---

## 1. 三层模型总览

| 层级 | 计划 | 文档 |
|---|---|---|
| 条目级 | Phase E（一期） | [ui-slots.md](./ui-slots.md) |
| **模块级** | **Phase F（二期，本文件）** | — |
| 页面级 | Phase G（三期） | [ui-workspace.md](./ui-workspace.md) |

---

## 2. UIModule 契约

```python
# plugins/qt_frontend/contracts/ui_module.py
class UIModule:
    module_id: str = ""  # 子类必填

    def build(self, host: Any) -> None:
        """构建模块 UI。所有产物 setattr(host, <原属性名>, <widget>)

        Args:
            host: 宿主窗口（实现 IWindowHost 协议或鸭子属性访问）。
                  根布局经 host.layout() 获取（首个模块 build 前需已创建）。
        """
        raise NotImplementedError

    def teardown(self, host: Any) -> None:
        """销毁模块产物（默认空：Qt 父子树随窗口销毁；有外部资源才需实现）"""
```

### 铁律

- **build 产物属性必须 setattr 挂回 host**（与原 setup_ui 同名）
- 宿主类其余代码靠属性访问，**属性名变更 = 破坏性重构，禁止**
- 局部 layout / 临时变量保持局部（不挂 host）

---

## 3. 五个系统模块

五个默认模块由 `qt_frontend/services/__init__.py` 提供，源码位于 `plugins/qt_frontend/widgets/modules/`。`widgets/ui_composition.py` 装配模块并记录每个窗口实际使用的实例。在线编辑方式见 [Qt 热重载](drifox-zero.md#在原窗口里改-qt)。

| module_id | 源码文件 | 职责 | 产物属性（完整 setattr 清单） |
|---|---|---|---|
| `title_bar` | `plugins/qt_frontend/widgets/modules/title_bar_module.py` | 标题栏（项目文件夹 icon + 项目名 / 分支 / 会话标题下拉 / 余额 / 编码计划环 / 上下文用量） | `diff_btn`(兼容占位 None) `_project_branch_container` `_project_avatar`（folder icon 按钮）`_project_label`（可见项目名）`_branch_widget` `title_edit`（显示态即会话下拉按钮，`menuRequested` 弹菜单）`balance_display` `coding_plan_ring` `_coding_plan_hidden` `context_usage_ring` |
| `chat_area` | `plugins/qt_frontend/widgets/modules/chat_area_module.py` | 对话滚动区 + 消息容器 + 装饰层 | `chat_scroll_area` `chat_container` `chat_layout` `_decoration_layer` `_apply_decorations` `_scroll_to_bottom_button`（`_top_card_container`/`_bottom_card_container` 由 setup_ui 头部预创建，**非**本模块产物） |
| `system_cards` | `plugins/qt_frontend/widgets/modules/system_cards_module.py` | 六张系统卡懒创建 + 项目选择卡 | `_history_card` `_history_popup_card` `_share_card` `_share_card_content` `_memory_card` `_memory_card_popup` `_model_config_card` `_model_config_popup` `_model_selector_card` `_model_selector_card_content` `_tool_control_card` `_project_selector_card` `_project_selector_card_content` `_project_new_edit` `_project_new_btn` `_project_open_folder_btn` `_project_import_btn` `_question_floating_widget` |
| `input_card` | `plugins/qt_frontend/widgets/modules/input_card_module.py` | 输入卡/附件区/命令三卡 | `_bottom_input_container` `_bottom_input_layout` `_input_card` `_input_card_wrapper` `_attach_container` `_attach_layout` `input_area` `_command_card` `_file_mention_card` `_undo_delete_card` `_undo_delete_store` `_truncation_sentinel` `_pending_send_after_truncation` `_pending_send_user_text`（无 `_attachments`/`_history_working_attachments`——原文档有误） |
| `bottom_toolbar` | `plugins/qt_frontend/widgets/modules/bottom_toolbar_module.py` | 底部工具栏（模型选择/工具切换/记忆/历史/新会话等） | `_bottom_toolbar_strip` `_model_btn_container` `_model_sep_name` `_model_sep_usage` `current_model_btn` `_model_btn_icon` `_model_btn_text` `settings_btn` `_settings_btn_icon` `effort_btn` `_settings_effort_label` `_current_provider_name` `_current_model_name` `_user_manually_selected_model` `_tool_toggle_btn` `_tool_danger_label` `_tool_safe_label` `_tool_restore_btn` `_toolbar_capsule` `memory_btn`(None) `history_btn`(None) `new_session_btn` `_plugin_input_buttons` `_input_glow_underlay` `_input_card_primary_shadow` `_input_card_ambient_shadow` `_bottom_toolbar_shadow` `_input_card_focused` `_input_area_collapsed` |

> ⚠️ 覆盖 `input_card` 插件时 `input_area` 必须保持 `SendableTextEdit` 兼容接口
> （`sendMessageRequested`/`stopMessageRequested` 信号等），宿主其余代码依赖它。

### 输入历史与工作台搜索

- 输入历史仅在回看时显示在输入框右上方。欢迎页复用项目选择器右侧的空间，团队或插件入口已占用上沿时单独排一行。底部工具栏保持原有留白。
- ↑ 查看更早一条，↓ 逐条返回，按下或点击 Esc 恢复原草稿和附件。只回看时切换会话保留原草稿，点击正文、编辑文字或更改图片会采用当前条目。
- 位置数字立即变化，短线从当前进度过渡到目标。减少动效时直接到位。空间不足时优先保留 Esc 和计数，键盘仍可操作。旧版自定义编辑器未提供 `historyPositionChanged` 时不显示导航。
- 工作台搜索在候选确认后更新插件结果。拼音组字时保留滚动位置和当前选项，方向键与回车交给输入法。超过 128 项的清单延后创建屏外图标和操作按钮，仍能用 Tab 定位、Alt + ↑↓ 排序以及拖动排序。

### 会话页的全高消息视口

内置 `title_bar`、`chat_area`、`input_card` 和 `bottom_toolbar` 装配完成后，主窗用 `ChatViewport` 将消息视口延伸到标题和输入框背后。插件替换上述任一模块时保留其布局。欢迎页沿用原有排版。

- 标题、上下卡片、补全和输入区继续由 Qt 布局。可读区随它们的实际高度变化，用于翻页、搜索、提问跳转和阅读锚点。贴底时展开草稿会带着末条消息上移，回看历史时保留当前位置。
- 实色背景沿用消息列底色在上下边缘绘制渐变。透明背景只衰减视口内容的透明度，保留面板和壁纸颜色。消息不足一屏时关闭渐变。
- 长提问在气泡内滚动，到达边界后继续同向滚动会交给消息列表。输入框两侧的空白也可滚动对话。列表滑块平时淡出，滚动或悬停时显示，拖动范围延伸至输入框右侧。
- 回归用例在 `tests/ui/test_session_bar_solid_layout.py`，颜色检查从整窗取样，以便包含父级绘制的真实背景。

### 纵向滚动与边界回弹

- 普通 Qt 列表、文本框和滚动面板按需接入统一滚轮处理。插件可用 `drifox_zero.sdk.install_fast_wheel` 显式接入。嵌套区域优先滚动内容，向同一方向到达边界后交给外层。滚动条的数值和范围只反映真实内容位置，越界位移在松手后复原。
- 本地插件 WebView 使用共享的 `servo-scrollbars.js`，由 Servo 处理正常滚动。到达边界后页面上报列表的可见矩形，Qt 裁切并平移最新画面。拖动和回位都由 `utils/scroll_elasticity.py` 驱动，回弹期间无需逐帧重排网页。远程网页、已有变换和裁剪的控件保留自己的行为。
- WebUI 的滚动节点可设置 `data-drifox-elastic="off"` 关闭回弹。历史列表在 `drifox-elastic-start` 和 `drifox-elastic-end` 之间让状态点跟着行移动，回位后才刷新覆盖层坐标。搜索和重排前通过 `document` 派发 `drifox-elastic-cancel` 清除位移。

---

## 4. UIComposition.compose

```python
# plugins/qt_frontend/widgets/ui_composition.py
def compose(
    host: Any,
    module_ids: List[str],
    root_layout_factory: Optional[Callable[[Any], Any]] = None,
) -> Dict[str, Optional[str]]:
    """按 module_ids 顺序装配 UIModule 到 host

    Returns:
        {module_id: 状态}——"system" / 插件名 / "failed" / 缺失时 None
    """
```

### 装配顺序

```python
_SYSTEM_MODULE_ORDER = ["title_bar", "chat_area", "system_cards", "input_card", "bottom_toolbar"]
```

### 失败隔离

单模块 `build()` 抛异常不影响其他模块——记 `logger.error` 并标记 `failed`。

### 根布局

主程序路径根布局已在 `setup_ui` 头部建好，传 `lambda h: None` 跳过根创建。

---

## 5. 插件 override 指南

### 5.1 注册

```python
def register_ui(registry):
    # 真实签名: register_ui_module(module_id, factory, plugin_name="system", priority=0)
    # priority >= 100 覆盖系统 priority=0；同 priority 后注册胜
    registry.register_ui_module(
        "input_card",
        MyCustomInputCardModule,  # 类引用（factory 在 get_ui_module 时实例化）
        plugin_name="my-plugin",
        priority=100,
    )
```

### 5.2 完整示例（覆盖 input_card）

```python
# plugins/my-plugin/ui/__init__.py
from drifox_zero.sdk import UIModule


class MyCustomInputCardModule(UIModule):
    module_id = "input_card"

    def build(self, host) -> None:
        from PyQt5.QtWidgets import QPlainTextEdit, QVBoxLayout, QWidget

        # 产物属性挂回 host（与系统默认同名：input_area 等）
        container = QWidget(host)
        lay = QVBoxLayout(container)
        host._bottom_input_container = container

        # 自定义输入框
        host.input_area = MyCustomTextEdit(container)
        lay.addWidget(host.input_area)
        # 关键：暴露与系统一致 signal 接口（sendMessageRequested/stopMessageRequested 等）
```

### 5.3 卸载自动回退

```python
# 插件卸载时
registry.unload_plugin("my-plugin")
# → register_ui_module("input_card", MyCustomInputCardModule, priority=100) 被清理
# → 重新 get_ui_module("input_card") 返回系统 InputCardModule（priority=0）
# → 下次窗口 setup_ui 自动恢复系统默认
```

### 5.4 优先级规则

- `SYSTEM_MODULE_PRIORITY = 0`（系统基线）
- 插件 `priority >= 100` 覆盖系统
- 同 priority 后注册胜（索引 tiebreaker）

---

## 6. 编写自定义模块检查清单

- [ ] 内置模块使用主程序的明暗图标和主题色。Qt 控件通过 `drifox_zero.sdk.ControlMetrics` 获取尺寸，嵌入页通过 `BorderRadius.CSS_VARS` 获取 `--r-control`、`--control-h`、`--switch-w` 和 `--switch-h`。外置插件继续使用 SDK 下发的主题变量。
- [ ] 用宽窗、窄分屏和深色主题检查搜索输入、长路径与下拉菜单。保留常用按钮和键盘操作，菜单应贴近触发控件，且在可见区域内。
- [ ] 频繁刷新的列表先移走旧控件，再延迟销毁。相同内容复用时要检查主题、字体和头像变更。隐藏页暂停纯显示计时器，后台任务继续接收输出。
- [ ] Servo 页面暂停时视口会缩至 1 × 1，跳过此时的文字适配和高度回报。恢复后检查选择状态和滚动位置。参考 `tests/widgets/test_settings_visual_layout.py`。

- [ ] 属性契约：grep 系统模块 `host.<attr>` 列表，确保子类 setattr 全部覆盖
- [ ] qapp 测试模板：

  ```python
  from PyQt5.QtWidgets import QVBoxLayout, QWidget

  def test_module_contract(qapp, fresh_registry):
      host = QWidget()
      QVBoxLayout(host)
      fresh_registry.register_ui_module("input_card", MyModule, plugin_name="test")
      fresh_registry.get_ui_module("input_card").build(host)
      for attr in ("_bottom_input_container", "input_area", ...):
          assert hasattr(host, attr)
  ```

- [ ] 启动冒烟点检表：
  - [ ] 连续粘贴两张图片，用方向键查看历史输入，再按 Esc，确认原草稿和两张附件都在。发送时连按回车和按钮只提交一次。
  - [ ] 选中草稿正文，再从审阅页引用改动，正文保留且引用只追加一次。
  - [ ] 切换深色、浅色和跟随系统，检查草稿和焦点。放大工坊浮动行中的文字，检查按钮和标签能完整显示。
  - [ ] 在短窗口从引导进入 API Key 保存方式和配置同步，目标行须滚动到可见区域。搜索插件的清单 `keywords` 或配置字段，验证唯一匹配直达，多项匹配保留搜索词，搜索时不读取用户填写的值。
  - [ ] 在消息检查器和能力管理器筛选至空列表，按提示恢复匹配项。校验工具、权限和能力的开关状态不变。
  - [ ] 关闭再打开浮动卡，切换子代理任务、按项目恢复归档、为同名文件重复下载，确认草稿、归属和原文件均符合预期。
  - [ ] 本地兼容服务分别验证默认首轮和关闭标题生成、追问推荐后的请求，区分模型发现、对话和辅助调用。
  - [ ] 热重载（改插件文件触发）

---

## 7. 一期 → 二期 → 三期 集成

```
setup_ui 入口
  ├─ 根 QVBoxLayout（主程序）
  ├─ _register_system_ui_modules()   # 注册 5 个系统模块（plugins/qt_frontend/main_widget.py）
  └─ compose(host=self, module_ids=_SYSTEM_MODULE_ORDER)
       ├─ title_bar      → TitleBarModule.build（plugins/qt_frontend/widgets/modules/title_bar_module.py）
       ├─ chat_area      → ChatAreaModule.build（plugins/qt_frontend/widgets/modules/chat_area_module.py）
       ├─ system_cards   → SystemCardsModule.build（plugins/qt_frontend/widgets/modules/system_cards_module.py）
       ├─ input_card     → InputCardModule.build（plugins/qt_frontend/widgets/modules/input_card_module.py）← 插件可 override
       └─ bottom_toolbar → BottomToolbarModule.build（plugins/qt_frontend/widgets/modules/bottom_toolbar_module.py）
```

页面级（Phase G）独立于本路径：`WorkspacePageHost.attach_to(tab_window)` 在 `TabManagerWindow._setup_ui` 末尾挂载，挂到 `_content_area`（QStackedWidget）。