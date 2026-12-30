"""Standalone coding tools never require a desktop, host services or Qt."""

import asyncio
import sys
import pytest
from fox_runtime import create_coding_tools


def test_standalone_read_write_edit_and_shell(tmp_path):
    async def session():
        tools = {tool.name: tool for tool in create_coding_tools(tmp_path, session_id="files")}

        async def run(name, **args):
            return await tools[name].execute(args, metadata={"call_id": name}, cancel_event=asyncio.Event())

        await run("write", path="sample.txt", content="first line", description="create")
        assert "first line" in await run("read", path="sample.txt")
        await run("edit", path="sample.txt", oldString="first", newString="second", description="modify")
        assert (tmp_path / "sample.txt").read_text() == "second line"
        result = await run("bash", command=f'"{sys.executable}" -c "print(open(\'sample.txt\').read())"')
        assert "second line" in result

    asyncio.run(session())


def test_native_tool_allowlist_and_cancellation(tmp_path):
    (read,) = create_coding_tools(tmp_path, names=("read",))
    assert read.name == "read"
    cancel = asyncio.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        asyncio.run(read.execute({"path": "missing"}, metadata={}, cancel_event=cancel))
    with pytest.raises(ValueError):
        create_coding_tools(tmp_path, names=("unknown",))
