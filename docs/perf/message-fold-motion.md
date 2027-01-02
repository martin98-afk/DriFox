# 消息卡片手动开合

思考、工具详情、过程分组、工具区和原生 details 共用 group_dom 的动画时钟。
整卡在同一帧批量提交高度，按原有 16ms 间隔和高度去重规则向 Qt 报告，结束后复测。
初始同拍回调不消耗报告时隙。时钟跳过半程以上时最多补一个中间态。
高度采用两端减速的三次曲线，按实际移动距离限定在 96 至 192ms。
仅思考和工具正文随可见比例渐显，反向沿用上次展开高度。标题保持清晰。

流式思考及工具正文、减弱动效和超过 4000px 的开合直接使用终态。
自动归组、滚轮、焦点、页面回收与 Qt 的视口定位仍走原路径。

本地回归可运行以下命令，需要与仓库 VERSION 匹配的 Servo 宿主。

    python -m pytest tests/widgets/test_group_interaction.py tests/widgets/test_group_interrupt_motion.py
    python -m pytest tests/ui/test_compact_group_scroll.py::test_upper_group_keeps_reading_position tests/ui/test_message_fold_frames.py

## 父子同时开合

父级展开测量时只投影正在开合的后代终态，随后恢复其过渡高度。
未完成的原生 details 切换由共享帧统一上报。整卡回执可在第十字段附带嵌套开合的预留行数。
Qt 软件短卡只沿用已有绘制带上限以内的画布，校验 Servo 左上角标记后才提交对应卡高，
同拍应用布局和滚动锚点。旧协议、原生表面、流式和分带长卡保留原有提交路径。

    python -m pytest -s tests/ui/test_nested_fold_frames.py

DOM 采样包含相对毫秒、正文高度、父级和内层高度、内层标题位置。
QT 采样包含相对毫秒、卡高、正文控件高、距底距离、合成图顶部色标位置和末行色标距页脚距离。
COMPOSITE 是整卡抓图的高度及两端色标。测试使用本地合成工具结果。

## 迟到帧

探测窗超时只触发当前几何代次的重绘，最多三次。定时器和普通高度回报都不能替未到的嵌套画面提交卡高。
回收时取消等待。late 用例主动丢弃前 550ms 的待确认画面，检查等待期间旧卡高和像素不变，
并用与正常用例相同的逐帧断言验证恢复后的自然高度和连续开合。
