"""供线程、子解释器和 spawn 工作进程共同使用，工作进程无需导入 Qt 或应用。"""


def _checksum(data):
    value = 0
    for byte in data:
        value = (value + byte) % 65521
    return value.to_bytes(4, "little")


if __name__ == "__main__":
    import sys

    while size := sys.stdin.buffer.read(4):
        data = sys.stdin.buffer.read(int.from_bytes(size, "little"))
        sys.stdout.buffer.write(_checksum(data))
        sys.stdout.buffer.flush()
