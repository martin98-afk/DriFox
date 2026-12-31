"""工具插件的并发权限声明。"""

from drifox_zero.contracts.manifest_schema import read_manifest_data

def read_manifest_ptc_parallel(plugin_dir) -> bool:
    """插件是否声明脚本调用默认并发（plugin.json → ``ptc_parallel``）。

    仅显式 ``true`` 生效；该插件的 ``danger="safe"`` 工具注册时自动继承
    ``metadata["ptc_parallel"]=True``（工具级显式声明优先，可 ``False`` 关闭）。
    """
    return read_manifest_data(plugin_dir).get("ptc_parallel") is True
