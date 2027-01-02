# 安全设置

原生卡、网页和启动清理使用 tool_service 的 security_settings。security_view 返回编辑值、控件可用状态和规则数。change_security、change_rule、update_approval 在后端校验并保存，回执是更新后的视图。只有界面声明的字段可编辑，禁止任意配置路径。backup_limit_mb 单独提供启动配额。确认删除和打开文件夹仍由界面处理。运行时执行与审批权限不变。
