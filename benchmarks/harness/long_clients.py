"""隔离的原生 Pi、DSH、Claude Code 客户端，进程只拿到临时回环地址及随机凭据。"""

import json
import os
import time
import subprocess
from pathlib import Path

from tools.eol_guard import write_text_keep_eol as write

from .cross_clients import MODEL, home_env, process, restricted


def invoke(cmd, work, env, prompt, timeout):
    with process(
        cmd, env, work, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as proc:
        proc.communicate(prompt, timeout=timeout)
        end = time.monotonic()
        return dict(done=proc.returncode == 0, status="exit_" + str(proc.returncode), end=end, tools=[])


def cli(base):
    return str(Path(os.environ["CROSS_CLI_ROOT"]) / "node_modules" / base)


def pi(root, work, url, gate, prompt, timeout):
    env = home_env(root)
    agent = root / "pi"
    agent.mkdir()
    env.update(LOCAL_RELAY=gate, PI_SKIP_VERSION_CHECK="1", PI_CODING_AGENT_DIR=str(agent))
    config = dict(
        providers=dict(
            bench=dict(
                baseUrl=url,
                api="openai-completions",
                apiKey="$LOCAL_RELAY",
                models=[
                    dict(id=MODEL, name=MODEL, reasoning=True, input=["text"], contextWindow=1048576, maxTokens=262144)
                ],
            )
        )
    )
    write(agent / "models.json", json.dumps(config))
    cmd = [
        cli(".bin/pi"),
        "-p",
        "--mode",
        "json",
        "--no-session",
        "--provider",
        "bench",
        "--model",
        MODEL,
        "--thinking",
        "medium",
    ]
    return invoke(restricted(root, cmd), work, env, prompt, timeout)


def dsh(root, work, url, gate, prompt, timeout):
    env = home_env(root)
    env.update(LOCAL_RELAY=gate, DSH_HOME=str(root / "dsh"), DSH_TELEMETRY="off")
    patch = root / "bench.yml"
    write(
        patch,
        f"""- insert:
    - id: llm-pi-ai-bench
      name: '@deepseek-ai/dsh-llm-pi-ai/provider'
      config:
        provider: bench
        apiKeyEnv: LOCAL_RELAY
        api: openai-completions
        baseURL: {url}
        models:
          - id: {MODEL}
            contextWindow: 1048576
            maxTokens: 262144
- id: agent-default-model
  config:
    provider: bench
    model: {MODEL}
""",
    )
    cmd = [
        os.environ.get("CROSS_NODE", "node"),
        cli("@deepseek-ai/dsh/lib/bin.js"),
        "headless",
        "--patch",
        str(patch),
        "--permission-mode",
        "workspace-write",
        "--approval-policy",
        "never",
        "--json",
        "-",
    ]
    return invoke(cmd, work, env, prompt, timeout)


def claude(root, work, url, gate, prompt, timeout):
    env = home_env(root)
    env.update(
        ANTHROPIC_BASE_URL=url.removesuffix("/v1"),
        ANTHROPIC_API_KEY=gate,
        ANTHROPIC_MODEL=MODEL,
        ANTHROPIC_DEFAULT_HAIKU_MODEL=MODEL,
        ANTHROPIC_DEFAULT_SONNET_MODEL=MODEL,
        ANTHROPIC_DEFAULT_OPUS_MODEL=MODEL,
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        DISABLE_AUTOUPDATER="1",
        DISABLE_TELEMETRY="1",
        CLAUDE_CODE_TMPDIR=str(root / "tmp"),
        CLAUDE_CONFIG_DIR=str(root / "claude"),
        API_TIMEOUT_MS="3600000",
    )
    cmd = [
        cli("@anthropic-ai/claude-code-darwin-arm64/claude"),
        "-p",
        "--model",
        MODEL,
        "--output-format",
        "json",
        "--no-session-persistence",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        "Bash",
        "Read",
        "Write",
        "Edit",
        "Glob",
        "Grep",
        "--disallowedTools",
        "Agent",
        "Task",
        "WebFetch",
        "WebSearch",
    ]
    return invoke(restricted(root, cmd), work, env, prompt, timeout)
