"""向档案选择控件提供显示项。原始配置只在本插件内读取。"""

from drifox_zero.sdk import MODEL_TIERS, normalize_model_profiles
from drifox_zero.sdk import pool_for


def register_profile_choices() -> None:
    def publish(ready):
        read = ready["plugin.config.read"]

        def choices():
            profiles = normalize_model_profiles(read("model_profiles", ""))
            return [(profile["id"], profile["label"]) for profile in profiles]

        def profile_model(profile_id):
            if not read("tiered_models", False):
                return ""
            legacy = {tier: read(f"model_{tier}", "") for tier in MODEL_TIERS}
            profiles = normalize_model_profiles(read("model_profiles", ""), legacy)
            profile = next((p for p in profiles if p["id"] == profile_id), {})
            return str(profile.get("model") or "").strip()

        ready.provide("service.system-subagent:profile_choices", choices)
        ready.provide("service.system-subagent:profile_model", profile_model)

    pool = pool_for(surface="ui")
    if pool is not None:
        pool.inject("plugin.config.read", publish)
