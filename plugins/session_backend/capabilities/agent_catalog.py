"""按查询复制角色定义，读取者不能改写当前注册的智能体或访问管理器。"""

from copy import deepcopy
from types import SimpleNamespace


def agent_catalog(manager):
    if manager is None:
        from ..core.conversation.agent import AgentManager

        manager = AgentManager.get_instance()

    def query(method):
        def read(*args, **kwargs):
            return deepcopy(getattr(manager, method)(*args, **kwargs))

        return read

    return SimpleNamespace(
        **{
            key: query(key)
            for key in ("get_agent", "list_agents", "list_primary_agents", "list_subagents", "list_subagent_names")
        }
    )
