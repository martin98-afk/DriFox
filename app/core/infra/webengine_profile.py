"""兼容旧基准脚本的启动入口。Servo 在视图首次导航时创建独立存储。"""


def init_shared_web_profile(parent=None) -> None:
    """旧启动代码可继续调用；Servo 的视图生命周期由 ServoView 管理。"""
