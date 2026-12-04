"""通过 ACP 标准输入输出回显文字，独立进程运行。"""

import asyncio
from typing import cast

from acp import PROTOCOL_VERSION, Agent, run_agent
from acp.schema import AgentMessageChunk, InitializeResponse, NewSessionResponse, PromptResponse, TextContentBlock


class EchoAgent:
    def on_connect(self, conn):
        self.connection = conn

    async def initialize(self, protocol_version, client_capabilities=None, client_info=None, **kwargs):
        return InitializeResponse(protocol_version=PROTOCOL_VERSION)

    async def new_session(
        self, cwd, additional_directories=None, mcp_servers=None, system_prompt=None, config_options=None, **kwargs
    ):
        return NewSessionResponse(session_id="echo")

    async def prompt(self, session_id, prompt, **kwargs):
        for chunk in ("来自 ACP：", prompt[-1].text):
            update = AgentMessageChunk(content=TextContentBlock(text=chunk))
            await self.connection.session_update(session_id=session_id, update=update)
        return PromptResponse(stop_reason="end_turn")


if __name__ == "__main__":
    # SDK 的 Protocol 含所有可选扩展；回显进程仅协商基础会话。
    asyncio.run(run_agent(cast(Agent, EchoAgent())))
