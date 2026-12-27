"""普通聊天时加载语言服务配置不应引入整套协议类型。"""

import subprocess
import sys
from pathlib import Path


def test_config_only_skips_protocol():
    # 新进程避免同套测试先前导入协议导致假通过。
    code = """
import asyncio
import sys
from plugins.tool_runtime.lsp.lsp_manager import LspManager
from plugins.tool_runtime.lsp.lsp_client import LspClient
from plugins.tool_runtime.lsp.lsp_config import LspServerConfig

manager = LspManager()
cfg = LspServerConfig.from_dict('demo', {'command': 'demo'}, 'demo')
client = LspClient(cfg, '.')
assert not client.is_running
assert asyncio.run(client.document_symbols('demo.py')) is None
assert 'lsprotocol.types' not in sys.modules
assert 'pygls.client' not in sys.modules
"""
    subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[2], check=True, timeout=30)
