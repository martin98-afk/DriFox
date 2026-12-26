# -*- coding: utf-8 -*-
"""BuildSystemPrompt Hook — 会话交接文档使用指引

只对主智能体（current_role="primary"）输出。子智能体不写交接：
它们看到的是任务描述而非完整会话，写出来的交接没有接手价值。

指引只讲「何时写、写什么」，不重复工具 schema 里的格式约束。
"""

_HANDOFF_GUIDE = """## 会话交接（update_handoff）
上下文较长或任务告一段落时写交接文档；`switch: true` 在本轮结束后开新会话接着干，只暂存进度传 false。写一次覆盖一次，不必每轮写。
时机：功能改完并通过验证、方案定案或推翻旧方案；遇阻塞需用户确认、准备切到不相关任务；上下文接近上限（系统会提示）。
以用户最新更正为准，区分已验证、失败、未核实，保留回读路径及不可重复执行的操作。不要传递临时权限或密钥。
内容六节与长度限制见工具说明；只写文档本身，不复述对话、不写元描述。"""


def hook(event: str, context: dict) -> str:
    """输出交接文档使用指引（仅主智能体）。

    必须带 <handoff_guide> 分区标签：system prompt 里每一块都要有边界，
    裸 markdown 会和相邻插件的内容粘在一起，模型分不清归属。
    """
    if (context or {}).get("current_role") != "primary":
        return ""
    return f"<handoff_guide>\n{_HANDOFF_GUIDE}\n</handoff_guide>"
