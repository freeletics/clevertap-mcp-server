"""Protocol-level error type, shared by every tool handler."""


class MCPError(Exception):
    """Raise from call_tool() to return a JSON-RPC protocol error (not a tool-level error).

    Ported verbatim from the previous HTTP implementation; server.py maps it onto the
    JSON-RPC error channel.
    """

    def __init__(self, code, message):
        self.code = code
        self.message = message
