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

