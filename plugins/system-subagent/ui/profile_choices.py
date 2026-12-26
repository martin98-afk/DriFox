"""向档案选择控件提供显示项。原始配置只在本插件内读取。"""

from app.plugins.contracts.subagent import normalize_model_profiles
from app.plugins.sdk import pool_for


def register_profile_choices() -> None:
    def publish(ready):
        read = ready["plugin.config.read"]

        def choices():
            profiles = normalize_model_profiles(read("model_profiles", ""))
            return [(profile["id"], profile["label"]) for profile in profiles]

        ready.provide("service.system-subagent:profile_choices", choices)

    pool = pool_for(surface="ui")
    if pool is not None:
        pool.inject("plugin.config.read", publish)
