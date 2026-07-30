#!/usr/bin/env python3
"""Self-check: python3 test_server.py

No framework, no fixtures, no network. Asserts the things that would silently break the
deployment: the tool/handler wiring, the read-only boundary, and the JSON-RPC dispatch.
"""

import json
import os
import subprocess
import sys
import urllib.request

# Ensure a clean environment regardless of the developer's shell.
for _var in ("CLEVERTAP_ACCOUNT_ID", "CLEVERTAP_PASSCODE", "CLEVERTAP_TOKEN"):
    os.environ.pop(_var, None)

from clevertap_mcp import CleverTapMCPServer, MCPError  # noqa: E402
from clevertap_mcp import analytics, app  # noqa: E402
import server  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def _no_network(*_args, **_kwargs):
    raise AssertionError(
        "the test suite tried to reach the network — a handler path is not stubbed. "
        "These tests must never touch the real CleverTap API."
    )


# Fail loudly instead of silently calling CleverTap if a stub is ever missed.
urllib.request.urlopen = _no_network


def test_tool_registration():
    assert len(app.ALL_TOOLS) == 34, len(app.ALL_TOOLS)
    assert len(app.WRITE_TOOLS) == 16, sorted(app.WRITE_TOOLS)
    reads = {t["name"] for t in app.ALL_TOOLS} - app.WRITE_TOOLS
    assert len(reads) == 18, sorted(reads)
    assert set(app.HANDLERS) == {t["name"] for t in app.ALL_TOOLS}
    # Every tool name is namespaced, so nothing collides with another server behind a gateway.
    for tool in app.ALL_TOOLS:
        assert tool["name"].startswith("clevertap_"), tool["name"]
        assert tool["description"].strip(), tool["name"]
        assert tool["inputSchema"]["type"] == "object", tool["name"]


def test_tool_modes():
    full = CleverTapMCPServer("clevertap-integration", "integration")
    ro = CleverTapMCPServer("clevertap-production", "production", mode="read")
    wo = CleverTapMCPServer("clevertap-production", "production", mode="write")

    assert len(full.tools()) == 34
    assert len(ro.tools()) == 18
    assert len(wo.tools()) == 16
    assert not (app.WRITE_TOOLS & {t["name"] for t in ro.tools()})
    assert {t["name"] for t in wo.tools()} == app.WRITE_TOOLS
    # read and write must partition the 34 exactly — a deployment may run a read instance and
    # a write instance behind one gateway, where an overlap is a duplicate tool name.
    assert not ({t["name"] for t in ro.tools()} & {t["name"] for t in wo.tools()})
    assert {t["name"] for t in ro.tools()} | {t["name"] for t in wo.tools()} == {
        t["name"] for t in full.tools()
    }

    for bad in ("readonly", "READ", "", "none"):
        try:
            CleverTapMCPServer("x", "production", mode=bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"mode={bad!r} should have been rejected")

    # Every tool must carry an explicit hint, in both directions. The MCP spec defaults an
    # absent readOnlyHint to false and an absent destructiveHint to true, so a read tool with
    # no annotations reads to a client as "not read-only, potentially destructive" — this bit
    # us live: a client bucketed all 34 tools (including the 18 reads) under "Write/delete
    # tools" needing approval, because only the 16 writes carried annotations at all.
    for tool in full.tools():
        is_write = tool["name"] in app.WRITE_TOOLS
        annotations = tool.get("annotations", {})
        assert annotations.get("destructiveHint") == is_write, \
            f"{tool['name']}: destructiveHint={annotations.get('destructiveHint')}, write={is_write}"
        assert annotations.get("readOnlyHint") == (not is_write), \
            f"{tool['name']}: readOnlyHint={annotations.get('readOnlyHint')}, write={is_write}"

    # The environment label reaches the model on every tool.
    assert all("ENVIRONMENT: CleverTap PRODUCTION" in t["description"] for t in ro.tools())


def test_modes_refuse_out_of_scope_tools_before_any_request():
    """No credentials are set, so a refusal here cannot be the not-configured guard."""
    ro = CleverTapMCPServer("clevertap-production", "production", mode="read")
    for name in sorted(app.WRITE_TOOLS):
        try:
            ro.call_tool(name, {"confirm": True})  # confirm=true must NOT get through
        except MCPError as e:
            assert "CLEVERTAP_TOOLS=read" in e.message, e.message
        else:
            raise AssertionError(f"{name} was not refused in read mode")

    wo = CleverTapMCPServer("clevertap-production", "production", mode="write")
    for name in sorted({t["name"] for t in app.ALL_TOOLS} - app.WRITE_TOOLS):
        try:
            wo.call_tool(name, {})
        except MCPError as e:
            assert "CLEVERTAP_TOOLS=write" in e.message, e.message
        else:
            raise AssertionError(f"{name} was not refused in write mode")


def test_missing_credentials_is_a_tool_error_not_a_crash():
    server_obj = CleverTapMCPServer("clevertap-production", "production")
    text, is_error = server_obj.call_tool("clevertap_get_user_profiles", {"email": "a@b.c"})
    assert is_error is True
    assert "no credentials configured" in text
    assert "CLEVERTAP_ACCOUNT_ID" in text


def test_handler_wiring_reaches_the_request_layer():
    """Prove HANDLERS actually dispatch, and to the right CleverTap path."""
    calls = []

    def fake_poll(env, path, body):
        calls.append((path, body))
        return {"status": "success", "count": 7}

    original = analytics.ct_request_with_poll
    analytics.ct_request_with_poll = fake_poll
    try:
        srv = CleverTapMCPServer("clevertap-integration", "integration")
        srv.env["account_id"] = "id"  # bypass the not-configured guard
        srv.env["passcode"] = "pass"
        text, is_error = srv.call_tool(
            "clevertap_get_event_count",
            {"event_name": "Charged", "from": 20260101, "to": 20260131},
        )
    finally:
        analytics.ct_request_with_poll = original

    assert is_error is False, text
    assert json.loads(text)["count"] == 7
    # The two counts tools share one handler via a lambda — assert the path didn't swap.
    assert calls[0][0] == "/1/counts/events.json", calls
    assert calls[0][1]["event_name"] == "Charged", calls


def test_jsonrpc_dispatch():
    srv = CleverTapMCPServer("clevertap-integration", "integration")
    rpc = server.handle_rpc

    init = rpc(srv, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "clevertap-integration"
    assert init["result"]["capabilities"] == {"tools": {}, "resources": {}}

    # Mode is stated once here rather than appended to all 34 tool descriptions, which would
    # cost ~265 tokens per session to say what this says for ~14.
    for mode, expect in (("read", "READ-ONLY"), ("write", "WRITE-ONLY"), ("all", "Both read and write")):
        s = CleverTapMCPServer("x", "production", mode=mode)
        assert expect in s.instructions(), (mode, s.instructions())
        assert not any(expect in t["description"] for t in s.tools()), \
            f"mode {mode}: scope leaked into tool descriptions — that is the expensive place"

    # A notification (no "id") must produce no response at all.
    assert rpc(srv, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    assert rpc(srv, {"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}
    assert len(rpc(srv, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]) == 34

    res = rpc(srv, {"jsonrpc": "2.0", "id": 4, "method": "resources/list"})["result"]["resources"]
    assert res[0]["uri"] == "clevertap://reference"
    read = rpc(srv, {"jsonrpc": "2.0", "id": 5, "method": "resources/read",
                     "params": {"uri": "clevertap://reference"}})
    assert "CLEVERTAP API REFERENCE" in read["result"]["contents"][0]["text"]
    assert rpc(srv, {"jsonrpc": "2.0", "id": 6, "method": "resources/read",
                     "params": {"uri": "nope://x"}})["error"]["code"] == -32002

    assert rpc(srv, {"jsonrpc": "2.0", "id": 7, "method": "nope/nope"})["error"]["code"] == -32601

    # An unknown name is rejected before the credential check, so this holds unconfigured.
    unknown = rpc(srv, {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                        "params": {"name": "clevertap_nope", "arguments": {}}})
    assert unknown["error"]["code"] == -32601


def test_stdio_end_to_end():
    """Drive the real process over stdin/stdout — catches stdout pollution."""
    requests = "\n".join(
        json.dumps(r)
        for r in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        )
    )
    proc = subprocess.run(
        [sys.executable, os.path.join(HERE, "server.py")],
        input=requests + "\n",
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "CLEVERTAP_ENV": "production", "CLEVERTAP_TOOLS": "read"},
        cwd=HERE,
    )
    assert proc.returncode == 0, proc.stderr
    out = [json.loads(line) for line in proc.stdout.strip().split("\n") if line.strip()]
    # Exactly two responses: the notification must not have produced one.
    assert len(out) == 2, out
    assert out[0]["result"]["serverInfo"]["name"] == "clevertap-production"
    assert len(out[1]["result"]["tools"]) == 18, "read mode should expose 18 tools"
    assert "tools=read" in proc.stderr and "credentials=MISSING" in proc.stderr

    bad = subprocess.run(
        [sys.executable, os.path.join(HERE, "server.py")],
        input="not json\n", capture_output=True, text=True, timeout=30, cwd=HERE,
    )
    assert json.loads(bad.stdout.strip())["error"]["code"] == -32700

    for bad in ({"CLEVERTAP_ENV": "staging"}, {"CLEVERTAP_TOOLS": "readonly"}):
        rejected = subprocess.run(
            [sys.executable, os.path.join(HERE, "server.py")],
            input="", capture_output=True, text=True, timeout=30, cwd=HERE,
            env={**os.environ, **bad},
        )
        assert rejected.returncode == 2, (bad, rejected.stdout, rejected.stderr)


def test_identifier_types_filter_tool_schemas():
    """CLEVERTAP_IDENTIFIER_TYPES trims which id fields get_user_profiles/get_wallet_details expose."""
    proc = subprocess.run(
        [sys.executable, os.path.join(HERE, "server.py")],
        input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
        capture_output=True, text=True, timeout=30, cwd=HERE,
        env={**os.environ, "CLEVERTAP_IDENTIFIER_TYPES": "identity"},
    )
    assert proc.returncode == 0, proc.stderr
    tools = {t["name"]: t for t in json.loads(proc.stdout.strip())["result"]["tools"]}

    profiles_props = tools["clevertap_get_user_profiles"]["inputSchema"]["properties"]
    assert "email" not in profiles_props and "objectId" not in profiles_props
    assert "identity" in profiles_props

    wallet_props = tools["clevertap_get_wallet_details"]["inputSchema"]["properties"]
    assert set(wallet_props) == {"identity"}

    # A typo'd/unrecognised value must fall back to showing everything, not hide every option.
    fallback = subprocess.run(
        [sys.executable, os.path.join(HERE, "server.py")],
        input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
        capture_output=True, text=True, timeout=30, cwd=HERE,
        env={**os.environ, "CLEVERTAP_IDENTIFIER_TYPES": "bogus"},
    )
    assert fallback.returncode == 0, fallback.stderr
    fallback_tools = {t["name"]: t for t in json.loads(fallback.stdout.strip())["result"]["tools"]}
    fallback_props = fallback_tools["clevertap_get_user_profiles"]["inputSchema"]["properties"]
    assert {"identity", "email", "objectId"} <= set(fallback_props)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"\n{len(tests)} checks passed")


if __name__ == "__main__":
    main()
