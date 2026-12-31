"""Compatibility alias for the shared coding implementation."""

import sys

from drifox_coding import compression as _shared

# Preserve the original import path without creating a second module or state.
sys.modules[__name__] = _shared
