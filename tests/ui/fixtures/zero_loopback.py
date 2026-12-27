"""只使用公开 SDK 的本地 IM 平台。"""

import asyncio
from pathlib import Path

from drifox_zero.sdk import BasePlatformAdapter, GatewayPlatformDef, MessageEvent, SendResult


def write(path, data):
    path.write_bytes(data.encode("utf-8"))


root = Path(__file__).resolve().parents[3]


class Loopback(BasePlatformAdapter):
    platform_id = "zero-loopback"
    name = "本机验收"

    async def connect(self):
        write(root / "connected", "yes")
        self.job = asyncio.create_task(self.incoming())
        return True

    async def incoming(self):
        while not (root / "inbox").exists():
            await asyncio.sleep(0.04)
        await self.handle_message(
            MessageEvent(
                text="测试后台独立会话", chat_id="zero", user_id="person", platform=self.platform_id, message_id="turn1"
            )
        )
        routes = self.sessions()
        (session,) = (r for r in routes if r.platform == self.platform_id)
        write(root / "delivered", session.metadata["chat_session_id"])

    async def disconnect(self):
        if not self.job.done():
            self.job.cancel()

    async def send(self, chat_id, content, **kwargs):
        write(root / "outbox", content)
        return SendResult(success=True)

    async def get_chat_info(self, chat_id):
        return None


def register_services(pool):
    def start(ctx):
        register = ctx["service.system-im:register_platform"]

        def create():
            adapter = Loopback()
            adapter.sessions = ctx["service.system-im:sessions"]
            return adapter

        definition = GatewayPlatformDef("zero-loopback", "本机验收", create, is_enabled=lambda: True)
        ctx.on_dispose(register("zero-loopback", definition))

    pool.inject(["service.system-im:register_platform", "service.system-im:sessions"], start)
