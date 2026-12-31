"""长日志倒序查找。计时包括文档取文本、匹配计数和建立末尾高亮选区。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtGui import QTextDocument

from plugins.qt_frontend.widgets.message_search import _UserMatchWindow


@pytest.mark.perf
@pytest.mark.parametrize(
    ("unit", "query", "n"),
    [("---- ---- ", "--", 160000), ("🦊 2026-03-19 操作成功 ", "2026", 160000), ("【注意】错误❌🐾 ", "🐾", 160000)],
)
def test_reverse_dense_log(qapp, unit, query, n):
    text = unit * n
    total = text.count(query)
    doc = QTextDocument()
    doc.setPlainText(text)
    times = []
    for _ in range(10):
        start = perf_counter()
        window = _UserMatchWindow.build(doc, query, total - 1)
        times.append((perf_counter() - start) * 1000)
        assert window.total == total
        assert window.selections[-1].cursor.selectedText() == query
    print(f"{query} 共 {total} 处，末项定位中位 {median(times[1:]):.2f} ms，最慢 {max(times[1:]):.2f} ms")
