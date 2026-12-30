"""每代插件使用独立的快照、锁和类型，卸载时不会改变其他代。"""
from fox_runtime.coding import reading

exec(reading.__loader__.get_code(reading.__name__), globals())
