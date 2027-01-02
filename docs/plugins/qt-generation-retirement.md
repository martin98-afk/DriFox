# Qt 订阅代际回归

在隔离的 HOME 和 DRIFOX_DATA_DIR 下运行
`QT_QPA_PLATFORM=offscreen python -m pytest tests/plugins/test_qt_generation_retirement.py -v`。

窗口事件用例交替放弃和提交试载。每次切换后，在旧控件仍存活时发出信号，
验证只有当前代收到一次通知，再定向处理旧控件的 DeferredDelete。
最后分别检查插件卸载、重绑和提供方注销。

桌面入口按代独立执行。桌面生命周期的 start 和 stop 必须与本代启动作用域共用状态。
用 `python tools/verify_zero_reload.py --stress` 验证真实桌面、执行进程与文件监听回滚。

Servo 用例通过 `python -m pytest tests/widgets/test_servo_generation_retirement.py -v` 运行。
缺失宿主路径使用空临时目录，恢复路径需要项目指定版本的 drifox-servo-host。
两条路径各交替销毁 8 个启动失败的视图，检查进程对象和临时目录释放。
恢复路径每轮还会读取本地合成页面的标题，以排除旧页回执。
