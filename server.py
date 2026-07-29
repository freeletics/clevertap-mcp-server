#!/usr/bin/env python3
"""stdio entry point for the CleverTap MCP server.

Reads newline-delimited JSON-RPC 2.0 from stdin, writes responses to stdout. The host is
expected to bridge this stdio stream to HTTP, so the process never sees a network socket, a
token, or a user identity: login, per-user authorization and the audit trail belong to the
gateway in front of it, not here.

Deliberately dependency-free — no `mcp` SDK — so there is no package to fetch at startup, no
supply-chain surface on a process holding a CleverTap passcode, and nothing to re-port when
the SDK reshuffles its API, as it did between 1.x and 2.0.

  ponytail: hand-rolled JSON-RPC over ~90 lines of stdlib instead of the SDK, because the
  surface used here is 6 methods and this dispatch is a port of one that ran in production
  over HTTP. If we ever need sampling, elicitation, progress or resource subscriptions, take
  the SDK dependency instead of growing this.

Environment:
  CLEVERTAP_ACCOUNT_ID   X-CleverTap-Account-Id           (required to reach CleverTap)
  CLEVERTAP_PASSCODE     X-CleverTap-Passcode             (required to reach CleverTap)
  CLEVERTAP_TOKEN        X-CleverTap-Token                (optional; multi-campaign trigger only)
  CLEVERTAP_ENV          integration | production         (default: integration — labels only)
  CLEVERTAP_TOOLS        all | read | write               (default: all)
"""

import json
import os
import sys

from clevertap_mcp import CleverTapMCPServer, MCPError
from clevertap_mcp.app import TOOL_MODES

PROTOCOL_VERSION = "2025-03-26"


def _log(message):
    # stderr only — stdout carries the protocol and must stay clean.
    print(f"[clevertap-mcp] {message}", file=sys.stderr, flush=True)


def _env(name, default):
    return (os.environ.get(name) or default).strip().lower()


def handle_rpc(server, message):
    """One JSON-RPC message in, one response dict out (or None for notifications)."""
    method = message.get("method", "")
    params = message.get("params") or {}
    msg_id = message.get("id")
    is_notif = "id" not in message

    def ok(result):
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err(code, text):
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": text}}

    if method == "initialize":
        return ok(
            {
                "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": server.name, "version": server.version},
                # Sent once, unlike a tool description — see CleverTapMCPServer.instructions.
                "instructions": server.instructions(),
            }
        )

    if is_notif:
        return None

    if method == "ping":
        return ok({})

    if method == "resources/list":
        return ok({"resources": server.resources()})

    if method == "resources/read":
        uri = params.get("uri", "")
        text = server.read_resource(uri)
        if text is None:
            return err(-32002, f"Resource not found: {uri}")
        return ok({"contents": [{"uri": uri, "mimeType": "text/plain", "text": text}]})

    if method == "tools/list":
        return ok({"tools": server.tools()})

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            text, is_error = server.call_tool(name, args)
        except MCPError as e:
            return err(e.code, e.message)
        except Exception as e:  # noqa: BLE001 — never let one bad call kill the process
            _log(f"unhandled error in {name}: {type(e).__name__}: {e}")
            return err(-32603, f"Internal error in {name}: {e}")
        return ok({"content": [{"type": "text", "text": text}], "isError": is_error})

    return err(-32601, f"Method not found: {method}")


def main():
    env_key = _env("CLEVERTAP_ENV", "integration")
    if env_key not in ("integration", "production"):
        _log(f"CLEVERTAP_ENV must be 'integration' or 'production', got {env_key!r}")
        return 2

    mode = _env("CLEVERTAP_TOOLS", "all")
    if mode not in TOOL_MODES:
        _log(f"CLEVERTAP_TOOLS must be one of {list(TOOL_MODES)}, got {mode!r}")
        return 2

    server = CleverTapMCPServer(f"clevertap-{env_key}", env_key, mode=mode)

    configured = bool(server.env["account_id"] and server.env["passcode"])
    _log(
        f"{server.name} v{server.version} ready — {len(server.tools())} tools, "
        f"tools={mode}, credentials={'set' if configured else 'MISSING'}"
    )

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            print(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": "Parse error"},
                    }
                ),
                flush=True,
            )
            continue

        # A JSON-RPC batch is a list. MCP dropped batching in 2025-06-18, but the earlier
        # dispatcher accepted it and it costs two lines to keep.
        if isinstance(message, list):
            responses = [r for r in (handle_rpc(server, m) for m in message) if r is not None]
            if responses:
                print(json.dumps(responses), flush=True)
            continue

        response = handle_rpc(server, message)
        if response is not None:
            print(json.dumps(response), flush=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())
