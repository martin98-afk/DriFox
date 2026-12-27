"""只声明一个 Qt 查询能力，等上游就绪再向下游发布。"""

inject = ["service.qt_frontend:measure_input"]
_started = _stopped = 0


def apply(ctx):
    global _started
    _started += 1
    measure = ctx["qt_frontend:measure_input"]
    ctx.provide("measure", lambda: (*measure(), _started, _stopped))

    def stop():
        global _stopped
        _stopped += 1

    return stop
