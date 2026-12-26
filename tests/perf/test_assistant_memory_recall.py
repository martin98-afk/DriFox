"""120 天日志上的检索回归。只断言样本内容与预算，耗时供同机复测。"""

from datetime import date, timedelta
from statistics import median, quantiles
from time import perf_counter

import pytest

from plugins.assistant_hub.assistant_manager import AssistantManager
from tools.eol_guard import write_text_keep_eol


@pytest.mark.perf
def test_memory_recall_mixed_history(tmp_path, monkeypatch):
    monkeypatch.setattr(AssistantManager, "_instance", None)
    root = str(tmp_path)
    m = AssistantManager.get_instance(root_dir=root + "/hub")
    aid = m.active_id()
    wd = root + "/proj"
    st = m._core_store()
    folder = st.project_dir(wd, aid)
    folder.mkdir(parents=True)
    for d in range(120):
        day = (date(2025, 1, 1) + timedelta(days=d)).isoformat()
        txt = "\n\n".join(
            f"{day} 08:10:23 | INFO | 每日项目检查 | 测试记录 {n} 背景信息 {d}，工程实践和界面重构验证，保留数字 42，修复了 test_cli 中的交互提示。"
            + "经过多轮比较校验之后输出结论。" * 8
            for n in range(100)
        )
        write_text_keep_eol(folder / (day + ".md"), txt + "\n")
    for title, body in [
        ("模型选择器排查", "DeferredTaskQueue 二次入队未调度，provider 配置并未删除"),
        ("模型选择器复测", "切到其他窗口之后恢复，模型下拉框显示正常"),
        ("手动滚轮", "原生鼠标滚轮未通过实机验收，仍需检查事件链"),
        ("工具调用", "tool_execute 复用会话权限，失败时回到 tool_search"),
        ("渲染折叠", "ServoView 折叠后卡片丢帧，调小重绘范围"),
        ("消息卡片", "HistorySpan 占位恢复后补回提问卡"),
        ("归档日志", "ArchivePathError 由换行导致，迁移时保留 CRLF"),
    ]:
        m.append_daily(aid, wd, body, day, summary=title)
    queries = [
        ("上次模型选择器为什么为空", "DeferredTaskQueue"),
        ("上次选择器二次入队的问题修好了吗", "DeferredTaskQueue"),
        ("实体鼠标滚轮验证了吗", "未通过实机"),
        ("tool_execute 还能用吗", "会话权限"),
        ("servoview 卡片折叠如何优化", "丢帧"),
        ("切回会话，提问卡空白", "HistorySpan"),
        ("ArchivePathError", "CRLF"),
        ("处理一下日志", None),
        ("继续优化这个项目", None),
        ("please help me with this issue", None),
        ("模型训练准确率", None),
        ("之前鼠标和键盘的硬件型号", None),
        ("现在在做什么", None),
        ("测试通过了吗", None),
        ("帮我检查一下", None),
        ("let's fix this test failure", None),
    ]
    samples = []
    for i in range(60):
        q, expected = queries[i % len(queries)]
        t = perf_counter()
        out = m.recall_memory(aid, wd, q, session_id=f"s{i}")
        samples.append(1000 * (perf_counter() - t))
        if expected is not None:
            assert expected in out, (q, out)
        else:
            assert not out, (q, out)
        assert len(out) <= 800
    print("first_ms %.2f median_ms %.2f p95_ms %.2f" % (samples[0], median(samples), quantiles(samples, n=20)[18]))
    t = perf_counter()
    out = m.recall_memory(aid, wd, "上次模型选择器为什么为空")
    print("manual_ms %.2f" % (1000 * (perf_counter() - t)))
    assert "DeferredTaskQueue" in out
