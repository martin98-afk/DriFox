# 自制前端的展示操作

在 features 中逐项请求清单已授权的能力，经 desktop("describe") 查询。以下操作沿用同名能力 ID。

- ui.notify 接受字符串 title、message，可选 kind（success、info、warning、error）和整数 duration（毫秒，默认 5000，-1 常驻）。
- ui.tray.notify 只接受字符串 title、message，由宿主决定能否显示。
- theme.read 无参数，返回可用的 theme_id、theme_name、is_dark、font_family、font_size 及字符串颜色表 colors。
- ui.icons 无参数，返回排序的语义名称数组（含别名）。前端自行选择对应图形和缺省图标。
- desktop("ui.post", channel="ui.notify", notice={"title":"任务", "message":"完成"}) 请求宿主调度。
  channel 仅可为上述两个通知 ID，同时需要 ui.post 和目标权限。宿主可以在 UI 线程直接执行。
  通知和投递返回 null，不保证显示。退出后丢弃未执行的投递。

原生插件继续在本地使用 AppIcon 和 ui.post(callback)。跨端不接受回调，也不能按名称调用任意方法。
