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
    assert len(app.ALL_TOOLS) == 37, len(app.ALL_TOOLS)
    assert len(app.WRITE_TOOLS) == 16, sorted(app.WRITE_TOOLS)
    reads = {t["name"] for t in app.ALL_TOOLS} - app.WRITE_TOOLS
    assert len(reads) == 21, sorted(reads)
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

    assert len(full.tools()) == 37
    assert len(ro.tools()) == 21
    assert len(wo.tools()) == 16
    assert not (app.WRITE_TOOLS & {t["name"] for t in ro.tools()})
    assert {t["name"] for t in wo.tools()} == app.WRITE_TOOLS
    # read and write must partition the 37 exactly — a deployment may run a read instance and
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


def test_event_breakdown_aggregates_pages_without_personal_data():
    def rec(ts, wzrk_id, platform):
        return {"ts": ts, "event_props": {"wzrk_id": wzrk_id},
                "profile": {"platform": platform, "email": "a@b.c", "name": "X"}}

    pages = {
        "c1": {"records": [rec(20261203080000, "1796225863_20261203", "Android"),
                           rec(20261203090000, "1796225863_20261203", "Android"),
                           rec(20261203091500, "1796225863_20261203", "iOS")],
               "next_cursor": "c2"},
        "c2": {"records": [rec(20261203100000, "1796225863_20261202", "Android"),
                           rec(20261203100000, "999_20261203", "Android")],
               "next_cursor": "c3"},
        # An empty page with a next_cursor must not end the export.
        "c3": {"records": [], "next_cursor": "c4"},
        "c4": {"records": []},
    }
    pending = {"c2": 1}  # c2 answers "still in progress" once before it is ready
    calls = []

    def fake_request(env, method, path, body=None, params=None, timeout=None):
        calls.append((method, path, body, params))
        if method == "POST":
            return {"cursor": "c1"}
        if pending.get(params["cursor"]):
            pending[params["cursor"]] -= 1
            return {"status": "fail", "code": 2, "error": "Request still in progress, please retry later"}
        return pages[params["cursor"]]

    original, original_sleep = analytics.ct_request, analytics.time.sleep
    analytics.ct_request, analytics.time.sleep = fake_request, lambda _s: None
    try:
        srv = CleverTapMCPServer("clevertap-integration", "integration")
        srv.env["account_id"] = "id"
        srv.env["passcode"] = "pass"
        args = {
            "event_name": "Notification Viewed", "from": 20261203, "to": 20261203,
            "group_by": ["profile.platform", "hour"],
            "filters": [{"name": "wzrk_id", "operator": "contains", "value": "1796225863"}],
            "since_ts": 20261203084800,
        }
        text, is_error = srv.call_tool("clevertap_event_breakdown", args)
        # A page cap leaves a resumable cursor instead of silently dropping data.
        capped, _ = srv.call_tool("clevertap_event_breakdown", {**args, "max_pages": 1})
        # Identifying profile fields must never be groupable.
        try:
            srv.call_tool("clevertap_event_breakdown", {**args, "group_by": ["profile.email"]})
        except MCPError as e:
            rejected = "profile.email" in str(e)
        else:
            rejected = False
        # Past the time budget, return what was counted plus a cursor instead of hanging.
        budget, analytics.BREAKDOWN_TIME_BUDGET = analytics.BREAKDOWN_TIME_BUDGET, 0
        try:
            timed_out, _ = srv.call_tool("clevertap_event_breakdown", args)
        finally:
            analytics.BREAKDOWN_TIME_BUDGET = budget
    finally:
        analytics.ct_request, analytics.time.sleep = original, original_sleep

    assert json.loads(timed_out)["truncated"] is True and "time budget" in json.loads(timed_out)["note"]
    assert is_error is False, text
    out = json.loads(text)
    assert out["records_scanned"] == 5 and out["records_matched"] == 3 and not out["truncated"], out
    assert {(g["key"]["profile.platform"], g["key"]["hour"]): g["count"] for g in out["groups"]} == {
        ("Android", 2026120309): 1, ("iOS", 2026120309): 1, ("Android", 2026120310): 1,
    }, out
    assert "a@b.c" not in text and "a@b.c" not in capped
    assert json.loads(capped)["truncated"] is True and json.loads(capped)["next_cursor"] == "c2"
    assert calls[0][1] == "/1/events.json" and calls[0][3]["events"] == "false", calls[0]
    assert rejected


def test_event_breakdown_keeps_counts_on_failure_and_validates_args():
    pages = {
        "c1": {"records": [{"ts": 20261203080000, "event_props": {"Amount": 10.0, "Items": [{"id": 1}]}}],
               "next_cursor": "c2"},
        "c2": {"status": "fail", "error": "timed out"},
    }

    def fake_request(env, method, path, body=None, params=None, timeout=None):
        # Page reads are bounded by the remaining budget; step 1 gets the full HTTP timeout.
        limit = analytics.HTTP_TIMEOUT if method == "POST" else analytics.BREAKDOWN_TIME_BUDGET + 1
        assert timeout is not None and timeout <= limit, (method, timeout)
        return {"cursor": "c1"} if method == "POST" else pages[params["cursor"]]

    def rejects(args):
        try:
            srv.call_tool("clevertap_event_breakdown", args)
        except MCPError as e:
            return e.code == -32602
        return False

    original = analytics.ct_request
    analytics.ct_request = fake_request
    try:
        srv = CleverTapMCPServer("clevertap-integration", "integration")
        srv.env["account_id"] = "id"
        srv.env["passcode"] = "pass"
        base = {"event_name": "Charged", "from": 20261203, "to": 20261203,
                "group_by": ["event_props.Items"],
                "filters": [{"name": "Amount", "operator": "in", "value": [10]}]}
        text, is_error = srv.call_tool("clevertap_event_breakdown", base)
        bad = [
            {**base, "max_pages": "all"},
            {**base, "group_by": ["event_props.Email"]},
            {**base, "filters": [{"name": "Amount", "operator": "in", "value": "10"}]},
        ]
        rejected = [rejects(a) for a in bad]
    finally:
        analytics.ct_request = original

    out = json.loads(text)
    # A later page failing keeps the counts (10.0 matched 10, list value grouped) and the cursor.
    assert is_error is False and out["records_matched"] == 1, out
    assert out["groups"][0]["key"]["event_props.Items"] == '[{"id": 1}]', out
    assert out["truncated"] and out["next_cursor"] == "c2" and "page failed" in out["note"], out
    assert rejected == [True, True, True], rejected


def test_event_breakdown_first_page_failure_and_filter_forwarding():
    posts = []

    def fake_request(env, method, path, body=None, params=None, timeout=None):
        if method == "POST":
            posts.append(body)
            return {"cursor": "c1"}
        if params["cursor"] == "bad":
            return {"status": "fail", "error": "<html>" + "x" * 5000 + "</html>", "code": 502}
        return {"records": [{"ts": 20261203090000, "event_props": {"is_trial": True, "wzrk_id": "1_2"},
                             "session_props": {"Phone model": "Pixel"}}]}

    original = analytics.ct_request
    analytics.ct_request = fake_request
    try:
        srv = CleverTapMCPServer("clevertap-integration", "integration")
        srv.env["account_id"] = "id"
        srv.env["passcode"] = "pass"
        args = {"event_name": "X", "from": 20261203, "to": 20261203,
                "group_by": ["session_props.Phone model"], "since_ts": "20261203084800",
                "filters": [{"name": "wzrk_id", "operator": "contains", "value": "1"},
                            {"name": "is_trial", "operator": "equals", "value": "true"}]}
        text, is_error = srv.call_tool("clevertap_event_breakdown", args)
        failed_text, failed_error = srv.call_tool(
            "clevertap_event_breakdown", {"cursor": "bad", "group_by": ["date"]})
        try:
            srv.call_tool("clevertap_event_breakdown", {**args, "top_n": 0})
        except MCPError as e:
            top_n_rejected = e.code == -32602
        else:
            top_n_rejected = False
    finally:
        analytics.ct_request = original

    out = json.loads(text)
    # Harmless names containing "phone" stay groupable; "true" matches a boolean true.
    assert is_error is False and out["groups"] == [{"key": {"session_props.Phone model": "Pixel"}, "count": 1}], out
    # Only the operator confirmed live is forwarded to CleverTap.
    assert posts[0]["event_properties"] == [args["filters"][0]], posts
    failed = json.loads(failed_text)
    assert failed_error is True and failed["next_cursor"] == "bad" and len(failed["error"]) <= 500, failed
    assert top_n_rejected


def test_event_breakdown_resumed_calls_sum_correctly():
    # Page 1: A x2, B x1. Page 2: B x2, C x1. top_n=1 must not cut groups from a multi-call series.
    pages = {"c1": {"records": [{"ts": 1, "event_props": {"k": v}} for v in "AAB"], "next_cursor": "c2"},
             "c2": {"records": [{"ts": 1, "event_props": {"k": v}} for v in "BBC"]}}
    original = analytics.ct_request
    analytics.ct_request = lambda env, m, p, body=None, params=None, timeout=None: (
        {"cursor": "c1"} if m == "POST" else pages[params["cursor"]])
    try:
        srv = CleverTapMCPServer("clevertap-integration", "integration")
        srv.env["account_id"] = "id"
        srv.env["passcode"] = "pass"
        base = {"event_name": "E", "from": 1, "to": 1, "group_by": ["event_props.k"], "top_n": 1}
        first = json.loads(srv.call_tool("clevertap_event_breakdown", {**base, "max_pages": 1})[0])
        second = json.loads(srv.call_tool("clevertap_event_breakdown", {**base, "cursor": first["next_cursor"]})[0])
        single = json.loads(srv.call_tool("clevertap_event_breakdown", base)[0])
    finally:
        analytics.ct_request = original

    total = {}
    for g in first["groups"] + second["groups"]:
        total[g["key"]["event_props.k"]] = total.get(g["key"]["event_props.k"], 0) + g["count"]
    assert total == {"A": 2, "B": 3, "C": 1}, total
    # A single complete call still honours top_n.
    assert single["groups"] == [{"key": {"event_props.k": "B"}, "count": 3}], single


def test_breakdown_value_matching_and_identifying_names():
    same, ident = analytics._same, analytics._identifying
    assert same(10.0, 10) and same("10", 10.0) and same(True, "true")
    assert not same("Android", "android")  # strings stay case-sensitive
    assert not same("12345678901234567891", "12345678901234567892")  # no float collisions
    for name in ("Email ID", "user_email", "Customer Email", "phone_no", "Identity", "first_name",
                 "customer_id", "Phone", "mobile"):
        assert ident(name), name
    for name in ("Phone model", "Email opened", "Workout name", "name", "wzrk_id", "Campaign type",
                 "is_mobile", "iPhone"):
        assert not ident(name), name


def test_content_blocks_and_export_errors():
    from clevertap_mcp import campaigns, profiles

    calls = []

    def fake_request(env, method, path, body=None, params=None):
        calls.append((path, params))
        # CleverTap sometimes reports failures as status=success plus an error key.
        return {"status": "success", "error": "Invalid cursor"} if "cursor" in (params or {}) else {"status": "success"}

    originals = campaigns.ct_request, profiles.ct_request
    campaigns.ct_request = profiles.ct_request = fake_request
    try:
        srv = CleverTapMCPServer("clevertap-integration", "integration")
        srv.env["account_id"] = "id"
        srv.env["passcode"] = "pass"
        srv.call_tool("clevertap_list_content_blocks", {"pageSize": 500, "updatedFrom": "2026-12-01T00:00:00Z"})
        srv.call_tool("clevertap_list_content_blocks", {})
        srv.call_tool("clevertap_get_content_block", {"id": "42"})
        _, cursor_error = srv.call_tool("clevertap_get_events", {"cursor": "x"})
        try:
            srv.call_tool("clevertap_get_content_block", {"id": "abc"})
        except MCPError as e:
            bad_id = e.code == -32602
        else:
            bad_id = False
    finally:
        campaigns.ct_request, profiles.ct_request = originals

    assert calls[0] == ("/v1/contentBlock/list",
                        {"updatedFrom": "2026-12-01T00:00:00Z", "pageNumber": 1, "pageSize": 100}), calls[0]
    assert calls[1][1]["pageSize"] == 10, calls[1]
    assert calls[2] == ("/v1/contentBlock/info", {"id": 42}), calls[2]
    assert cursor_error is True and bad_id


def test_message_reports_name_filter_and_compact():
    from clevertap_mcp import campaigns

    report = {"status": "success", "total_results": 2, "messages": [
        {"message id": 1, "message_name": "pn_Wrapped_2026", "channel": "Push", "status": "draft",
         "start_date": "1 Dec, 2026", "labels": [], "data": [{"sent": 3, "viewed": 2, "clicked": 1}]},
        {"message id": 2, "message_name": "iam_advent", "channel": "InApp", "status": "draft",
         "start_date": "2 Dec, 2026", "labels": [], "data": [{"sent": 9, "viewed": 9, "clicked": 0}]},
        {"message id": 3, "message_name": "pn_wrapped_live", "channel": "Push", "status": "completed",
         "start_date": "2 Dec, 2026", "labels": [], "data": [{"sent": 9, "viewed": 9, "clicked": 0}]},
    ]}
    original = campaigns.ct_request
    campaigns.ct_request = lambda *a, **k: report
    try:
        srv = CleverTapMCPServer("clevertap-integration", "integration")
        srv.env["account_id"] = "id"
        srv.env["passcode"] = "pass"
        text, is_error = srv.call_tool("clevertap_get_message_reports", {
            "from": "20261101", "to": "20270131", "status": ["draft"],
            "name_contains": "wrapped", "compact": True,
        })
        plain, _ = srv.call_tool("clevertap_get_message_reports", {"from": "20261101", "to": "20270131"})
        as_string, _ = srv.call_tool("clevertap_get_message_reports",
                                     {"from": "20261101", "to": "20270131", "status": "draft"})
    finally:
        campaigns.ct_request = original

    assert is_error is False, text
    out = json.loads(text)
    assert out["total_results"] == 1, out
    assert out["messages"] == [{"message id": 1, "message_name": "pn_Wrapped_2026", "channel": "Push",
                                "status": "draft", "start_date": "1 Dec, 2026",
                                "sent": 3, "viewed": 2, "clicked": 1}], out
    # CleverTap ignores status=["draft"], so the server must drop the completed one itself.
    assert all(m["status"] == "draft" for m in out["messages"]), out
    # A single status sent as a string must not be split into letters.
    assert json.loads(as_string)["total_results"] == 2, as_string
    # Without the new arguments the response is passed through unchanged.
    assert json.loads(plain) == report


def test_profile_exports_wait_for_pending_pages_and_uploads_do_not_crash():
    from clevertap_mcp import profiles

    replies = iter([{"status": "success", "cursor": "c1"},
                    {"status": "fail", "code": 2, "error": "Request still in progress, please retry later"},
                    {"status": "success", "records": [{"x": 1}]}])
    calls = []

    def fake_request(env, method, path, body=None, params=None):
        calls.append((method, path, params))
        return {"status": "success"} if path == "/1/upload" else next(replies)

    original, original_sleep = profiles.ct_request, profiles.time.sleep
    profiles.ct_request, profiles.time.sleep = fake_request, lambda _s: None
    try:
        srv = CleverTapMCPServer("clevertap-integration", "integration")
        srv.env["account_id"] = "id"
        srv.env["passcode"] = "pass"
        text, is_error = srv.call_tool("clevertap_get_user_profiles",
                                       {"event_name": "App Launched", "from": 20261203, "to": 20261203})
        # These three write tools used to raise UnboundLocalError on every call (is_error shadowed).
        uploads = [
            srv.call_tool("clevertap_upload_user_profiles", {"records": [{"identity": "u1", "profileData": {}}]}),
            srv.call_tool("clevertap_upload_events", {"records": [{"identity": "u1", "evtName": "Probe"}]}),
        ]
    finally:
        profiles.ct_request, profiles.time.sleep = original, original_sleep

    assert is_error is False and json.loads(text)["records"] == [{"x": 1}], text

    # Still not ready after waiting: hand back the cursor instead of failing or losing it.
    original, original_timeout = profiles.ct_request, profiles.POLL_TIMEOUT
    profiles.ct_request = lambda *a, **k: {"status": "fail", "code": 2, "error": "Request still in progress"}
    profiles.POLL_TIMEOUT = 0
    try:
        pending, pending_error = srv.call_tool("clevertap_get_events", {"cursor": "slow"})
    finally:
        profiles.ct_request, profiles.POLL_TIMEOUT = original, original_timeout
    assert pending_error is False and json.loads(pending)["status"] == "pending", pending
    assert json.loads(pending)["cursor"] == "slow", pending
    assert calls[0][2]["events"] == "false" and calls[0][2]["batch_size"] == 100, calls[0]
    for upload_text, upload_error in uploads:
        assert upload_error is False and upload_text.startswith("DRY RUN"), upload_text


def test_jsonrpc_dispatch():
    srv = CleverTapMCPServer("clevertap-integration", "integration")
    rpc = server.handle_rpc

    init = rpc(srv, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "clevertap-integration"
    assert init["result"]["capabilities"] == {"tools": {}, "resources": {}}

    # Mode is stated once here rather than appended to all 37 tool descriptions, which would
    # cost ~265 tokens per session to say what this says for ~14.
    for mode, expect in (("read", "READ-ONLY"), ("write", "WRITE-ONLY"), ("all", "Both read and write")):
        s = CleverTapMCPServer("x", "production", mode=mode)
        assert expect in s.instructions(), (mode, s.instructions())
        assert not any(expect in t["description"] for t in s.tools()), \
            f"mode {mode}: scope leaked into tool descriptions — that is the expensive place"

    # A notification (no "id") must produce no response at all.
    assert rpc(srv, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    assert rpc(srv, {"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}
    assert len(rpc(srv, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]) == 37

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
    assert len(out[1]["result"]["tools"]) == 21, "read mode should expose 21 tools"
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
