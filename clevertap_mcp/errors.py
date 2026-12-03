"""Protocol-level error type, shared by every tool handler."""


class MCPError(Exception):
    """Raise from call_tool() to return a JSON-RPC protocol error (not a tool-level error).

    Ported verbatim from the previous HTTP implementation; server.py maps it onto the
    JSON-RPC error channel.
    """

    def __init__(self, code, message):
        self.code = code
        self.message = message


def int_arg(args, key, default):
    """Integer tool argument; a non-numeric value is a parameter error, not an internal one."""
    value = args.get(key)
    if value in (None, ""):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        raise MCPError(-32602, f"{key} must be an integer, got {value!r}") from None
