# 主智能体运行时

在清单的 `components` 中声明 `"agent_runtimes": true`，并在 `agent_runtimes/driver.py` 中导出 `register(registry)`。使用独立、稳定的 ID。`builtin` 由宿主保留。一个已注册的实例可能同时处理多个会话，每轮状态都放在 `run` 函数内部。

```python
from drifox_zero.sdk import AgentTurn


class Driver:
    id = "example-driver"
    label = "示例运行时"

    def run(self, turn: AgentTurn) -> None:
        while not turn.cancelled:
            step = turn.infer()
            if step is None:
                return
            if step.kind == "tools":
                if not turn.execute_tools():
                    return
            elif step.kind == "answer":
                if not turn.finish():
                    return


def register(registry):
    registry.register(Driver())
```

在原工作线程同步驱动当前回合。`retry` 会进入下一次推理。一次推理只提交一次工具批次或回复。由宿主负责审批、协议、历史和流式显示。`execute_tools()` 或 `finish()` 返回真时继续推理，返回假时结束本轮。验证时分别覆盖正常回复、工具执行、取消和两个会话并行的情形。
