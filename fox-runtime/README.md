# Fox Runtime

> Observe first. Leave a trace. Choose the right path.

Fox Runtime is a standalone headless agent engine. DriFox desktop and CLI
can select it for the primary conversation. It has no PyQt or model SDK dependency.

The fox in Fox Runtime represents adaptive execution with visible tracks. The
runtime inspects context and capability before acting, records the lineage of
each run, chooses among tools and agents, and keeps permissions bounded to the
current task.

Interactive hosts use `ApprovalBroker.request()` for asynchronous decisions.
A synchronous host can call `begin(request)` before notifying the frontend
and wait for the returned future. The first decision or cancellation wins.
Cancel the future on timeout. A host should scope the broker to one worker
or assign unique request IDs across concurrent runs.

The core loop receives a `ModelPort`, `ToolRegistry`, `PermissionPort`,
`ContextPort` and `TranscriptStore`. It emits ordered events and returns a
structured `RunResult` for completion, failure, cancellation, timeout and step
limits.

```python
from fox_runtime import AgentEngine, ToolRegistry

runtime = AgentEngine(model=my_model, tools=ToolRegistry([...]))
session = await runtime.create_session("project-1")
result = await runtime.run(session, user="inspect the failing test")
```

## Installation for standalone clients

The shared `drifox-coding` package contains the native file and shell
implementation and also has only standard-library dependencies. From the
repository root, install both local packages into the same Python 3.14+
environment:

```sh
uv pip install ./drifox_coding ./fox-runtime
```

An offline wheel installation also needs both matching wheels. For example,
install the two wheels from a local wheelhouse with `uv pip install --offline`
and `--no-index --find-links <wheelhouse> drifox-coding fox-runtime`. Existing
imports such as `fox_runtime.coding.files` remain aliases of the corresponding
`drifox_coding` modules; they share the same objects and caches.

See the [Fox Runtime product definition](PRODUCT.md)
for product positioning, design goals and the comparison with pi harness.

## DriFox integration

The [DriFox plugin](../plugins/fox-runtime/agent_runtimes/fox.py) registers
`fox-runtime` in the `agent_runtimes` component. Select **Fox Runtime** globally
or in a conversation's model parameters. New configurations default to Fox. DriFox binds
the selection at the start of each turn and falls back to the built-in driver
if the selected plugin is unavailable. Isolated plugin sessions follow the
same selection with in-memory auditing and their own tool and hook policies.

The DriFox plugin creates a session for each turn. The session owns execution,
cancellation, model steps, hooks and tool dispatch. DriFox supplies history,
streaming events, approvals and scoped model and external tool services.
Standalone clients can call `create_coding_tools(workspace, names=("read", "edit"))`
and register the resulting specs with `ToolRegistry`. Only enable trusted tools
and apply the appropriate permission policy before executing commands.

Bound mode enables run lineage, context ledgers, single-use capability leases
and an evidence graph for each selected turn. DriFox keeps the transcript and
projects context once. Fox archives references and measurements for the latest
512 runs under `plugin_data/fox-runtime/runs.sqlite3` in the host data directory.
Temporary chats stay in memory. Inspect the archive with `python -m tools.fox_audit`
from the DriFox checkout. The standalone `FoxRuntimeHost` API supports separate
tools, permissions and storage for other embedding applications.

The DriFox binding enables adaptive execution when selected. The host can
reuse a verified read snapshot within a turn, prefetch named inputs, compact
redundant tool results on send, check delivery receipts and request one
bounded correction. Each built-in child has its own tool allowlist and lease
scope. Standard chat still streams through DriFox. A draft subject to an
outstanding delivery check may wait until verification finishes.

Team sessions use their own runtime selection. Native DriFox children run a
separate bound engine with a task-specific permission domain. Their in-memory
observations are kept apart from the parent journal. The plugin publishes
optional read-only services under `service.fox-runtime:` for runtime summaries,
lineage, context, permissions, evidence, strategy and lifecycle events. Version
0.5 adds write receipt counts scoped to a list of tool calls and aggregate
counters for finished main runs since service load. Isolated plugin tasks use
the configured runtime without publishing their data or updating the journal. Hook
subscribers receive measurements on the host main loop. DriFox retains the
approval and blocking hooks. The [service contract](../docs/plugins/runtime-engines.md#fox-可选服务与-hook)
covers subscription lifetime, event semantics and retention.

For matching file tasks the local journal compares prefetch with model-led
tool selection. It ranks the last 24 matching observations by receipt success,
then elapsed time, requests and metered usage. Explicit user corrections can
revise the previous linked outcome. A matching write receipt proves the bytes
were saved. Logical correctness still requires task-specific verification.

See the [plugin contract](../docs/plugins/runtime-engines.md),
[adaptive benchmark](../benchmarks/harness/FOX_ADAPTIVE.md) and
[earlier governance benchmark](../benchmarks/harness/FOX_GOVERNANCE.md).
