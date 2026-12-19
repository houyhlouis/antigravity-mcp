"""Versions and capabilities of the documented transports."""
from .agy_cli import MIN_AGY_VERSION, TESTED_AGY_VERSIONS, compatibility

__all__ = ("MIN_AGY_VERSION", "TESTED_AGY_VERSIONS", "compatibility", "ACP_VERSION",
           "MCP_VERSIONS", "CLIENT_CAPABILITIES", "session_capabilities")

ACP_VERSION = 1
MCP_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
CLIENT_CAPABILITIES = {"fs": {"readTextFile": False, "writeTextFile": False},
                       "terminal": False, "elicitation": {"form": {}}}


def object_field(value, name):
    """Optional ACP objects may be absent or explicitly null."""
    field = value.get(name)
    return field if isinstance(field, dict) else {}


def session_capabilities(capabilities):
    result = {**object_field(capabilities, "session_capabilities"), **object_field(capabilities, "sessionCapabilities")}
    if capabilities.get("loadSession", capabilities.get("load_session")) is True:
        result.setdefault("load", {})
    return {k: v for k, v in result.items() if isinstance(v, dict) or v is True}
