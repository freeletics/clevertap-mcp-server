"""CleverTap MCP server — the CleverTap REST API as MCP tools.

    from clevertap_mcp import CleverTapMCPServer
    server = CleverTapMCPServer("clevertap-production", "production", mode="read")

Layout:
    config.py      region, timeouts, credentials from the environment, CleverTap path maps
    client.py      authenticated HTTP + the async-poll and error-shape quirks
    errors.py      MCPError
    profiles.py    profiles, events, device tokens          (7 tools)
    analytics.py   counts, trends, req_id polling           (6 tools)
    campaigns.py   campaigns and outbound messaging         (8 tools)
    segments.py    remote config, custom lists, catalog     (6 tools)
    loyalty.py     wallet, vouchers, coupons                (7 tools)
    reference.py   the clevertap://reference resource
    app.py         assembles the 37 tools from the five domain modules;
                   CleverTapMCPServer

`../server.py` is the stdio entry point.
"""

from .errors import MCPError
from .app import CleverTapMCPServer

__all__ = ["CleverTapMCPServer", "MCPError"]
