"""只保存能力引用，调用时解析当前提供者。"""

from drifox_zero.application import link

base_settings = link("service.foundation:settings")
extensions_components = link("service.extension_host:components")
