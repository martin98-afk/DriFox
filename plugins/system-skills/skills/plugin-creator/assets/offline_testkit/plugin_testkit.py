"""仅供插件测试使用。将已声明能力绑定到显式提供的测试替身。"""

from pathlib import Path

import drifox_zero

_kit = Path(__file__).resolve().parent
if Path(drifox_zero.__file__).resolve().is_relative_to(_kit):
    drifox_zero.configure(_kit)

from drifox_zero.capabilities.registry import CapabilityRegistry as CapabilityRegistry
from drifox_zero.testing import PluginTestRuntime as PluginTestRuntime
from drifox_zero.testing import make_context as make_context
