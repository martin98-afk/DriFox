# 在安装版里修改界面和开发插件

用户想换颜色或调整现有选项，先检查主题或插件设置。要写代码时按用途使用 plugin-creator 和 ui-plugin-creator。没有主程序源码也可以创建独立草稿。带「插件扩展」灵感位任务引用时按 ui-plugin-studio 的工作区和回执流程继续。

| 用户说法 | plugin_workspace 参数 |
| --- | --- |
| 在原窗口做玻璃气泡、动态壁纸、输入框描边 | ui=surface |
| 把原有输入框、会话栏和工作台重新布局 | ui=desktop，components=["ui"] |
| 新增原生卡片或窗口 | ui=native，components=["ui"]，按需选 position |
| 卡片内网页或虚拟长列表 | ui=web 或 web-list，components=["ui"] |
| 独立原生聊天前端，自建消息和输入界面 | ui=frontend |
| 整窗 HTML 聊天前端 | ui=web-frontend |

## 原窗口示例

用户说“把当前输入框加一圈微光”，保留原窗口。下面每行都是一次 plugin_workspace 调用。按需查协议，创建后在返回的草稿中编辑。用户只问可行性时查询 guide 和 describe 即可。

```json
{"action":"guide","ui":"surface"}
{"action":"describe","query":"ui.surfaces"}
{"action":"create","ui":"surface","name":"input-glow","title":"输入微光"}
{"action":"check","ui":"surface","name":"input-glow"}
{"action":"trial","ui":"surface","name":"input-glow","image":true}
```

修改已有草稿先 list，保留原有文件。示例自带波纹，用户只要描边时去掉波纹注册。只用公开接口和语义目标，保留输入、点击和发送。按需用 plugin_inspect 的 capabilities 查询本机接口注册状态。describe 返回的是契约，实际授权以运行回执为准。

check 仅静态检查。对获准运行的可信纯 UI 草稿用 trial 验证，查看宽窄图、绘制统计和自然重绘次数。surface 试运行在新对话，历史气泡需要另测长对话、滚动和重新加载。其他 UI 模式以各自 guide 为准。不将草稿或预览说成已经安装或发布。
