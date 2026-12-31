# 子代理执行器

在清单中启用 `components.subagent_executors`，并在 `capabilities` 声明 `runtime.executor.register`。将下列示例保存为 `subagent_executors/echo.py`。

```python
from drifox_zero.sdk import ExternalSubAgentExecutor


class EchoExecutor(ExternalSubAgentExecutor):
    id = "local-echo"

    def execute_turn(self, messages, model):
        return str(messages[-1]["content"])


def register(pool):
    pool["runtime.executor.register"](EchoExecutor)
```

为子代理预设设置 `executor: {kind: local-echo}`。执行器的 `id` 需要小写且唯一，`builtin` 为保留值。注册能力只在入口调用期间有效。

`ExternalSubAgentExecutor` 是试行接口。宿主负责线程、收件箱和历史检查点。耗时的外部操作需检查 `self.cancelled`，在取消、超时或异常退出时释放外部资源。
