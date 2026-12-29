"""混排日志定位开头、中部和结尾时的选区构建耗时。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtGui import QTextDocument

from plugins.qt_frontend.widgets.message_search import _UserMatchWindow

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("word", ["LoG", "错误码 ERR"])
def test_log_search(qapp, word):
    document = QTextDocument()
    line = f"🐾 {word} "
    document.setPlainText(line * 50000)
    stride = len(line.encode("utf-16-le")) // 2
    for index in (0, 25000, 49999):
        samples = []
        for _ in range(13):
            start = perf_counter()
            match = _UserMatchWindow.build(document, word.lower(), index)
            samples.append((perf_counter() - start) * 1000)
            assert match.total == 50000
            cursor = match.selections[index - match.first].cursor
            assert cursor.selectedText() == word and cursor.selectionStart() == stride * index + 3
        print(f"日志 {word} {index} 中位 {median(samples):.3f} ms，最大 {max(samples):.3f} ms")
