---
description: 管理子代理任务
type: function
shortcut: Ctrl+Shift+A
argument-hint:
  "[--detail]": "显示子代理详细日志面板"
  "[--create=]": "进入创建子代理工作流预设"
mutex_groups:
  mode: ["--detail", "--create="]
prompt_sections:
  --create=: "create"
---

<!-- section:create -->
根据用户描述，用 subagent_create 保存可复用的子代理预设。按职责选择权限档，按预期任务难度填写 model_tier（top 顶级、high 高级、medium 中级、basic 基础）。返回预设 ID 和派发示例。

$ARGUMENTS
