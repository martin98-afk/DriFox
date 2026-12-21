# Fox Runtime

> Observe first. Leave a trace. Choose the right path.

Fox Runtime is the headless agent engine shared by DriFox desktop, gateways,
background jobs and plugins. It has no PyQt or model SDK dependency.

The fox in Fox Runtime represents adaptive execution with visible tracks. The
runtime inspects context and capability before acting, records the lineage of
each run, chooses among tools and agents, and keeps permissions bounded to the
current task.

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

See [`docs/architecture/fox-runtime.md`](../docs/architecture/fox-runtime.md)
for product positioning, design goals and the comparison with pi harness.

## DriFox integration

The desktop session runner creates one Fox Runtime engine per conversation.
DriFox's live plugin registry is projected into Fox `ToolSpec` objects, the
existing `ToolExecutor` is exposed through `ToolPort`, and the active
permission policy is exposed through `PermissionPort`. The same tool schemas
are passed back to the model transport so plugin capabilities have one source
of truth. Context projections publish `context_audit` events through
the runtime event sink and run transcript.

The bridge is intentionally host-side. Fox Runtime itself does not import
PyQt, DriFox modules or a model SDK.

`FoxRuntimeHost` is the integration boundary. A host injects a `ModelPort`,
`ToolPort`, permission policy and optional context pipeline. The runtime owns
the run loop, transcript, cancellation, approval waits, hooks and event
lineage. Plugins install through `RuntimePluginHost`, so their source remains
visible in tool schemas and hook diagnostics.

