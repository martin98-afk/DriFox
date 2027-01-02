# 前端挂载生命周期

宿主内部的 `mount(scope, dispatch, detach)` 在构造前登记一次性回收动作。显式卸载和作用域关闭共用 unmount。构造失败或重入卸载时，在宿主线程记录完部分成果后撤销。调度器只由宿主提供。插件不接收管理对象，也不能提交卸载代码给其他插件。

- `ui.slots` 的 register、update、unregister 以插件、槽位、条目和本次加载作用域定位。Qt 适配器负责派生入口、命令、自动配置卡恢复和刷新。隔离进程沿用受限代理。
- `ui.surfaces` 的 register、update、unregister 以插件和条目定位并核对作用域。snapshot 返回状态，resolve 仍是 Qt 专属控件入口。绘制、替换层互斥和异常时恢复底图留在 Qt。隔离视图不能接管绘制。
- `ui.panels` 的 list 返回描述。create 只从已登记的工厂在 Qt 父容器中创建新面板。调用方作用域关闭、控件销毁、提供方换代都会释放面板。
- `ui.card.show` 的 reveal 和 `ui.card.hide` 的 global_scope 仅控制所属卡片。原有单参开关、窗口内隐藏语义不变。reveal 返回后再次核对登记对象才投递数据。
- `ui.welcome.refresh` 仅刷新本插件当前显示的页签，换代后终止本次刷新。
- `ui.exclusive` 和原有 enter/exit 别名共用每个窗口、作用域和来源的锁。退出或卸载时只释放自身来源。
