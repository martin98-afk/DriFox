# 桌面插件管理 v1

这些是受信桌面客户端的本地接口。版本由方法后缀标识。公开 SDK 权限、插件身份、
会话归属和安装确认仍由原宿主校验。不能把整个本地服务暴露给远端或第三方插件。

| 接口 | 输入与结果 |
| --- | --- |
| ui_settings.directory_v1 | 按插件分组的注册位置，可附已覆盖名称列表 uncovered_by。返回 plugins 和 total。只供展示。 |
| ui_settings.layout_allowed_v1 | 宿主注册表提供 owner、command 和 places。执行前需重新核对当前注册项。禁止用远端提交的位置授权。 |
| ui_settings.navigation_v1 | search 为真时附加搜索字段、阈值目标。search_versions_v1 返回每个插件的声明代号，代号变化时重建索引。 |
| ui_settings.form_description_v1 | 插件名映射到 generation、title 和 fields。字段含 revision。无声明返回空值。 |
| ui_settings.retry_failed_v1 | 传插件名和目录中的 generation。返回 stale、unchanged 或 attempted，最终结果以宿主状态为准。 |
| component_switches.switch_v1 | 传 comp:插件:组件 或 item:插件:组件:细项、布尔值和当前面板允许的组件。无变化返回空值，变更保存后返回 queued。 |
| desktop_runtime.subscribe_changes_v1 | 订阅返回释放函数。变更通知有 version、_plugin_name、_event_seq 和各视图失效标记。序号只在当前宿主实例内有效。 |
| desktop_runtime.reload_status_v1 | 插件名映射到 state 和 detail。状态为 current、partial、retained 或 failed。 |

开关的 observe 是本地传输适配器，传递 reloading 和最终的 applied、unchanged 或 failed。
每条回执带 plugin、component、parent_enabled、rebuild 和 refresh_children。
宿主在下一轮事件循环复查已保存的开关，再执行目标重载。窗口关闭不撤销已提交的设置。
耗时的进程内插件装载仍需宿主线程，回执不保证插件代码执行时延。

local_form_values_v1 和 save_local_control_v1 仅供本机设置控件回显，可能含凭据。
读操作校验 generation 和有序 revisions，写操作同时校验 generation、key 和 revision。
旧控件不得重试写入新声明。local_form_action 仅用于本机已声明工具对话框。
试制安装的审批回调、SDK 对象和原生挂载对象不属于可序列化消息。

## 对话助手的插件设置

受信桌面入口在当前窗口和会话内核对调用权限，再绑定本地回调。工具参数不能指定回调。
ui_settings.inspect_assistant_v1 负责字段筛选、分页、模型清单和范围版本。
ui_settings.configure_assistant_v1 复查 AI 接管与退出状态，逐插件比较原值并保存、回读和发布事件。
批量操作遇到冲突即停止，已写入的插件不会回滚。只向本地控件回显插件名、声明代号、
字段名、字段代号与新值，工具只取得原有回执。
候选回调绑定 model_selection.assistant_model_choices_v1，仅返回经过筛选的聊天模型名称。
应用偏好行与控件回显由 Qt 绑定。原始声明、非限定字段读写与整表读取不再经 ui_settings 发布。

## 试制工作区

ui_sources.accept_request_v1 在当前数据根核对项目编号和工作目录，只接收完整首稿、
创建、进度与预览请求。调用方保留请求序号和无效首稿摘要。请求文件不能触发安装。
preview_source_v1、snapshot_v1 和 matches_work_v1 共用唯一工作目录与目标名校验。
宿主解析试选声明，trial_changed_v1 排除运行时配置后比较安装基线与试选结果。
Qt 负责预检子进程、控件挂载和交互，加载前由 check_snapshot_v1 再次核对该版本的文件。
正式安装仍须通过原有 review_trial 的一次性确认和权限复查。
