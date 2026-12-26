# -*- coding: utf-8 -*-
"""BuildSystemPrompt Hook — 会话交接文档使用指引

只对主智能体（current_role="primary"）输出。子智能体不写交接：
它们看到的是任务描述而非完整会话，写出来的交接没有接手价值。

指引只讲「何时写、写什么」，不重复工具 schema 里的格式约束。
"""

_HANDOFF_GUIDE = """用户要求交接、长任务需移交或上下文将满时用 update_handoff。只存进度 switch=false，切换会话续做用 true。
按最新更正写六节，区分已验证、失败与未核实，保留回读路径及不可重复的操作，不传密钥或临时权限。"""


def hook(event: str, context: dict) -> str:
    """输出交接文档使用指引（仅主智能体）。

    必须带 <handoff_guide> 分区标签：system prompt 里每一块都要有边界，
    裸 markdown 会和相邻插件的内容粘在一起，模型分不清归属。
    """
    if (context or {}).get("current_role") != "primary":
        return ""
    return f"<handoff_guide>\n{_HANDOFF_GUIDE}\n</handoff_guide>"
