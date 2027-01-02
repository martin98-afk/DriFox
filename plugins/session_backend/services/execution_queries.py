"""只输出会话动作和选项所需的数据，不传递智能体或目录管理器。"""

from copy import deepcopy


def member_options(backend):
    manager = backend.agent_manager
    if manager is None:
        return None
    return [
        {"value": agent.name, "description": (getattr(agent, "description", "") or "").strip()}
        for agent in manager.list_agents(include_hidden=False)
        if agent.mode in ("subagent", "all")
    ]


def task_roles(backend):
    manager = backend.agent_manager
    if manager is None:
        return None
    return [agent.name for agent in manager.list_agents(include_hidden=True)]


def spawn_roles(backend, entries):
    """排队期间角色可能被卸载，执行前按名称复核并保留每项的工作说明。"""
    manager = backend.agent_manager
    accepted, missing = [], []
    for entry in entries:
        raw = entry.get("agent_name") if isinstance(entry, dict) else entry
        name = str(raw or "").strip()
        if not name:
            continue
        if manager is None or manager.get_agent(name) is None:
            missing.append(name)
        else:
            accepted.append(dict(deepcopy(entry), agent_name=name) if isinstance(entry, dict) else name)
    return accepted, missing


def workspace_extras(backend, project, root):
    memory = backend.memory_manager
    if memory is None:
        return None
    if not root or not project:
        return []
    return list(memory.additional_workspaces(project, root) or [])


def project_directory(backend, project):
    memory = backend.memory_manager
    return memory.get_working_directory(project) if memory and project else ""


def remember_directory(backend, project, workdir):
    memory = backend.memory_manager
    if memory and project and workdir:
        memory.set_working_directory(project, workdir)


def select_runtime(backend, sid, runtime_id):
    """运行时选择只写入仍由该连接持有且仍选中的会话。"""
    from ..dependencies import agent_runtimes
    from .session_access import is_current

    if not is_current(backend, sid):
        return False
    session = backend.session_manager.get_current_session()
    return agent_runtimes.set_session_choice(session, sid, runtime_id)
