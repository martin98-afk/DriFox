"""MCP startup confirmation routed to the selected frontend contract.

This service owns no decisions and never runs a process. A missing frontend
cannot supply consent. Callers still enforce the security gate and wait for an
explicit user decision, including configuration revalidation.
"""

from drifox_zero.application import optional


_frontend_consent = optional("frontend.mcp_launch_consent")


def mcp_launch_consent(name, argv, source, done):
    if not _frontend_consent:
        return None
    return _frontend_consent(name, argv, source, done)
