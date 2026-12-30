"""各运行入口共享的任务清理策略。"""

import gc


def _compact_process_heap_after_cleanup():
    """只回收第 0 代的短期循环引用，其余由解释器自动调度。

    worker 收尾可能在界面线程持锁执行。清理次数与堆压力无关，
    部分 3.14 版本的 collect(1) 也会扫描老对象，耗时随存活堆增长。
    """
    gc.collect(0)
