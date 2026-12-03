"""Counts, trends, and the async req_id poller. Read-only by nature."""

import json
import time
from decimal import Decimal, InvalidOperation

from .errors import MCPError, int_arg
from .config import HTTP_TIMEOUT, POLL_INTERVAL, POLLABLE_PATHS
from .client import ct_request, ct_request_with_poll, format_pollable_response, is_error


def _handle_counts(env, path, args):
    event_name, from_, to = args.get("event_name"), args.get("from"), args.get("to")
    if not (event_name and from_ and to):
        raise MCPError(-32602, "event_name, from, and to are required")
    body = {"event_name": event_name, "from": from_, "to": to}
    if args.get("event_properties"):
        body["event_properties"] = args["event_properties"]
    resp = ct_request_with_poll(env, path, body)
    return format_pollable_response(resp, path)


_SAFE_PROFILE_FIELDS = {"platform"}  # never identity/email/name: results flow into model context
_GROUP_PREFIXES = ("event_props.", "session_props.", "profile.")
# Event/session property names that hold identifying values; never groupable. A name is blocked
# when it ends with one of these (case, spaces, _ and - ignored): "user_email" and "Email ID" are
# blocked, "Phone model", "Email opened" and "Workout name" stay usable. Best-effort, not a
# guarantee: other property values come back verbatim.
_IDENTIFYING_SUFFIXES = (
    "email", "emailid", "emailaddress", "phoneno", "phonenumber", "mobileno", "mobilenumber",
    "identity", "objectid", "userid", "customerid", "fullname", "firstname", "lastname",
)
# Matched exactly only: as suffixes they would block "is_mobile", "iPhone", "Smartphone".
_IDENTIFYING_EXACT = {"phone", "mobile"}
# Only operators confirmed live on the export are forwarded to CleverTap; the rest are applied
# locally only, so an unknown server-side meaning can't silently drop records.
_SERVER_FILTER_OPS = {"contains"}


def _identifying(name):
    n = name.lower().replace(" ", "").replace("_", "").replace("-", "")
    return n in _IDENTIFYING_EXACT or n.endswith(_IDENTIFYING_SUFFIXES)


def _same(v, x):
    """Export values and filter values differ in type (10 vs 10.0 vs "10", True vs "true")."""
    if isinstance(v, bool) or isinstance(x, bool):
        return str(v).lower() == str(x).lower()
    if str(v) == str(x):
        return True
    try:  # Decimal, not float: long numeric ids must not collide
        return Decimal(str(v)) == Decimal(str(x))
    except (InvalidOperation, TypeError, ValueError):
        return False


_LOCAL_OPS = {
    "equals": lambda v, x: v is not None and _same(v, x),
    "contains": lambda v, x: v is not None and str(x) in str(v),
    "not_contains": lambda v, x: v is None or str(x) not in str(v),
    "in": lambda v, x: v is not None and any(_same(v, i) for i in x),
    "not_in": lambda v, x: v is None or not any(_same(v, i) for i in x),
    "exists": lambda v, x: v is not None,
    "not_exists": lambda v, x: v is None,
}
BREAKDOWN_MAX_PAGES = 1000
# Stay well inside a gateway's request timeout; a longer job resumes from next_cursor.
BREAKDOWN_TIME_BUDGET = 25


def _group_value(record, field):
    ts = record.get("ts") or 0  # YYYYMMDDHHMMSS as exported
    if field == "date":
        return ts // 1000000
    if field == "hour":
        return ts // 10000
    section, _, name = field.partition(".")
    value = (record.get(section) or {}).get(name)
    # Lists/objects (e.g. Charged "Items") aren't hashable group keys.
    return json.dumps(value, sort_keys=True) if isinstance(value, (list, dict)) else value


def _validate_breakdown_args(args):
    if not (args.get("cursor") or (args.get("event_name") and args.get("from") and args.get("to"))):
        raise MCPError(-32602, "Provide event_name+from+to, or a cursor to resume a truncated breakdown.")
    group_by = args.get("group_by") or []
    if not isinstance(group_by, list) or not group_by:
        raise MCPError(-32602, "group_by must be a non-empty array")
    for field in group_by:
        ok = field in ("date", "hour") or (
            isinstance(field, str) and field.startswith(_GROUP_PREFIXES) and field.partition(".")[2]
        )
        if not ok:
            raise MCPError(-32602, f"unsupported group_by field {field!r}")
        if field.startswith("profile.") and field.partition(".")[2] not in _SAFE_PROFILE_FIELDS:
            raise MCPError(-32602, f"{field!r} not allowed: only profile.platform (no identifying fields)")
        if _identifying(field.partition(".")[2]):
            raise MCPError(-32602, f"{field!r} not allowed: looks like an identifying field")
    filters = args.get("filters") or []
    for f in filters:
        if not isinstance(f, dict) or f.get("operator") not in _LOCAL_OPS or not f.get("name"):
            raise MCPError(-32602, f"bad filter {f!r}; operators: {', '.join(_LOCAL_OPS)}")
        if f["operator"] in ("in", "not_in") and not isinstance(f.get("value"), list):
            raise MCPError(-32602, f"filter {f!r}: in/not_in need a list value")
    if int_arg(args, "top_n", 200) < 1:
        raise MCPError(-32602, "top_n must be at least 1")
    return group_by, filters


def _handle_event_breakdown(env, args):
    """Page through the event export and return only aggregated counts.

    The export returns ~1000 records (several MB, including name/email) per page, so paging it
    through the model is both slow and leaks personal data; aggregating here avoids both.
    """
    group_by, filters = _validate_breakdown_args(args)
    since, until = int_arg(args, "since_ts", None), int_arg(args, "until_ts", None)
    max_pages = min(int_arg(args, "max_pages", 100), BREAKDOWN_MAX_PAGES)
    top_n = int_arg(args, "top_n", 200)

    # Budget covers step 1 too, and each page request gets only the remaining time (min 5 s),
    # so one slow page can't run past a gateway's request timeout.
    deadline = time.time() + BREAKDOWN_TIME_BUDGET

    def remaining():
        return max(5, deadline - time.time())

    cursor = args.get("cursor")
    if not cursor:
        body = {"event_name": args["event_name"], "from": args["from"], "to": args["to"]}
        server_filters = [f for f in filters if f["operator"] in _SERVER_FILTER_OPS]
        if server_filters:
            # Undocumented for the export, but confirmed live: the export honours event_properties
            # (a campaign filter cut a 215k-record day to 37k). Filters are still re-applied
            # locally below, because "contains" on the server also matched a few extra records.
            body["event_properties"] = server_filters
        params = {"batch_size": 5000, "app": "false", "events": "false", "profile": "false"}
        # Full timeout: step 1 only returns a cursor, and a wide range can take CleverTap a while.
        step1 = ct_request(env, "POST", "/1/events.json", body=body, params=params, timeout=HTTP_TIMEOUT)
        if "cursor" not in step1:
            return json.dumps(step1, indent=2), True
        cursor = step1["cursor"]

    counts, scanned, matched, pages, stop_reason, waiting = {}, 0, 0, 0, "max_pages", False
    failed = None
    while cursor and pages < max_pages:
        if time.time() >= deadline:
            stop_reason = "export still being prepared" if waiting else "time budget"
            break
        page = ct_request(env, "GET", "/1/events.json", params={"cursor": cursor}, timeout=remaining())
        if page.get("code") == 2:
            # Confirmed live on the exports: "Request still in progress" — the page isn't ready
            # yet. Wait and retry the same cursor; the deadline above bounds the waiting.
            waiting = True
            time.sleep(POLL_INTERVAL)
            continue
        waiting = False
        if is_error(page):
            # Keep what was counted and the failed cursor, so the caller can resume from it.
            failed = page
            stop_reason = f"page failed: {str(page.get('error') or page)[:200]}"
            break
        pages += 1
        records = page.get("records") or []
        for rec in records:
            scanned += 1
            ts = rec.get("ts") or 0
            if (since and ts < since) or (until and ts >= until):
                continue
            props = rec.get("event_props") or {}
            if not all(_LOCAL_OPS[f["operator"]](props.get(f["name"]), f.get("value")) for f in filters):
                continue
            matched += 1
            key = tuple(_group_value(rec, g) for g in group_by)
            counts[key] = counts.get(key, 0) + 1
        # Only a missing next_cursor ends the export; an empty page may be followed by more.
        cursor = page.get("next_cursor")

    rows = sorted(counts.items(), key=lambda kv: -kv[1])
    # top_n only on a single complete call: in a resumed series every call must return all its
    # groups, or summing the calls undercounts groups that miss one call's top_n.
    if not (cursor or args.get("cursor")):
        rows = rows[:top_n]
    result = {
        "status": "success",
        "pages_read": pages,
        "records_scanned": scanned,
        "records_matched": matched,
        "distinct_groups": len(rows),
        "groups": [{"key": dict(zip(group_by, k)), "count": c} for k, c in rows],
        "truncated": bool(cursor),
    }
    if cursor:
        result["next_cursor"] = cursor
        result["note"] = (
            f"Stopped early ({stop_reason}). Call again with this cursor and the same group_by/"
            "filters/since_ts/until_ts, then add the counts together."
        )
    if failed:
        result["error"] = str(failed.get("error") or failed)[:500]  # 5xx bodies can be whole HTML pages
    # Only an error when nothing was counted; partial counts plus a cursor are still useful.
    return json.dumps(result, indent=2), bool(failed) and pages == 0


def _handle_real_time_counts(env, args):
    body = {}
    for key in ("user_type", "session_source", "browser", "os", "device"):
        if args.get(key):
            body[key] = True
    resp = ct_request(env, "POST", "/1/now.json", body=body)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_top_property_counts(env, args):
    event_name, from_, to, groups = args.get("event_name"), args.get("from"), args.get("to"), args.get("groups")
    if not (event_name and from_ and to and groups):
        raise MCPError(-32602, "event_name, from, to, and groups are required")
    body = {"event_name": event_name, "from": from_, "to": to, "groups": groups}
    resp = ct_request_with_poll(env, "/1/counts/top.json", body)
    return format_pollable_response(resp, "/1/counts/top.json")


def _handle_trends(env, args):
    event_name, from_, to, groups = args.get("event_name"), args.get("from"), args.get("to"), args.get("groups")
    if not (event_name and from_ and to and groups):
        raise MCPError(-32602, "event_name, from, to, and groups are required")
    body = {"event_name": event_name, "from": from_, "to": to, "groups": groups}
    if "unique" in args:
        body["unique"] = bool(args["unique"])
    if args.get("sum_event_prop"):
        body["sum_event_prop"] = args["sum_event_prop"]
    resp = ct_request_with_poll(env, "/1/counts/trends.json", body)
    return format_pollable_response(resp, "/1/counts/trends.json")


def _handle_poll_result(env, args):
    endpoint, req_id = args.get("endpoint"), args.get("req_id")
    path = POLLABLE_PATHS.get(endpoint)
    if not path or req_id in (None, ""):
        raise MCPError(
            -32602,
            "endpoint (one of: " + ", ".join(POLLABLE_PATHS) + ") and req_id are required",
        )
    resp = ct_request(env, "GET", path, params={"req_id": req_id})
    return format_pollable_response(resp, path)


_TOOL_GET_EVENT_COUNT = {
    "name": "clevertap_get_event_count",
    "description": (
        "Get the total count of an event within a date range, optionally filtered by event "
        "properties. May respond with status=partial while processing — this tool polls briefly "
        "inline and falls back to clevertap_poll_result if it's still not ready."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "event_name": {"type": "string"},
            "from": {"type": "integer", "description": "Start date, YYYYMMDD"},
            "to": {"type": "integer", "description": "End date, YYYYMMDD"},
            "event_properties": {
                "type": "array",
                "items": {"type": "object", "additionalProperties": True},
                "description": 'Optional filters, e.g. [{"name": "value", "operator": "contains", "value": "piz"}]',
            },
        },
        "required": ["event_name", "from", "to"],
    },
}


_TOOL_GET_PROFILE_COUNT = {
    "name": "clevertap_get_profile_count",
    "description": (
        "Get the count of distinct user profiles that performed an event within a date range, "
        "optionally filtered by event properties. May respond with status=partial while "
        "processing — this tool polls briefly inline and falls back to clevertap_poll_result if "
        "it's still not ready."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "event_name": {"type": "string"},
            "from": {"type": "integer", "description": "Start date, YYYYMMDD"},
            "to": {"type": "integer", "description": "End date, YYYYMMDD"},
            "event_properties": {
                "type": "array",
                "items": {"type": "object", "additionalProperties": True},
                "description": 'Optional filters, e.g. [{"name": "value", "operator": "contains", "value": "piz"}]',
            },
        },
        "required": ["event_name", "from", "to"],
    },
}


_TOOL_REAL_TIME_COUNTS = {
    "name": "clevertap_real_time_counts",
    "description": (
        "Get a real-time count of active users over the past 5 minutes, optionally broken down "
        "by user_type, session_source, browser, os, and/or device."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "user_type": {"type": "boolean", "description": "Break down by new vs. returning"},
            "session_source": {"type": "boolean"},
            "browser": {"type": "boolean"},
            "os": {"type": "boolean"},
            "device": {"type": "boolean"},
        },
    },
}


_TOOL_TOP_PROPERTY_COUNTS = {
    "name": "clevertap_top_property_counts",
    "description": (
        "Get the most/least frequent values of one or more properties (event, profile, session, "
        "app, demographics, technographics, reachability, or geo fields) for an event within a "
        "date range. May respond with status=partial while processing — this tool polls briefly "
        "inline and falls back to clevertap_poll_result if it's still not ready."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "event_name": {"type": "string"},
            "from": {"type": "integer", "description": "Start date, YYYYMMDD"},
            "to": {"type": "integer", "description": "End date, YYYYMMDD"},
            "groups": {
                "type": "object",
                "additionalProperties": True,
                "description": (
                    "Map of arbitrary keys to breakdown specs, e.g. "
                    '{"foo": {"property_type": "event_properties", "name": "Amount", "top_n": 10, "order": "desc"}}. '
                    "property_type: event_properties, profile_fields, session_properties, app_fields, "
                    "demographics, technographics, reachability, or geo_fields."
                ),
            },
        },
        "required": ["event_name", "from", "to", "groups"],
    },
}


_TOOL_TRENDS = {
    "name": "clevertap_trends",
    "description": (
        "Get daily/weekly/monthly event trends for an event within a date range (max 1 year, up "
        "to 5 groups). Set unique=true for distinct-user counts, or sum_event_prop to sum a "
        "numeric event property instead of counting occurrences. May respond with status=partial "
        "while processing — this tool polls briefly inline and falls back to clevertap_poll_result "
        "if it's still not ready."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "event_name": {"type": "string"},
            "from": {"type": "integer", "description": "Start date, YYYYMMDD"},
            "to": {"type": "integer", "description": "End date, YYYYMMDD"},
            "groups": {
                "type": "object",
                "additionalProperties": True,
                "description": 'Map of arbitrary keys to {"trend_type": "daily"|"weekly"|"monthly"}, max 5 entries.',
            },
            "unique": {"type": "boolean", "description": "Count distinct users instead of total occurrences"},
            "sum_event_prop": {"type": "string", "description": "Sum this numeric event property instead of counting"},
        },
        "required": ["event_name", "from", "to", "groups"],
    },
}


_TOOL_POLL_RESULT = {
    "name": "clevertap_poll_result",
    "description": (
        "Retrieve the result of a query that was still status=partial after inline polling from "
        "clevertap_get_event_count, clevertap_get_profile_count, clevertap_top_property_counts, or "
        "clevertap_trends. Use the exact endpoint and req_id values from that prior response."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "endpoint": {
                "type": "string",
                "enum": list(POLLABLE_PATHS),
                "description": "Which tool's query this req_id belongs to",
            },
            "req_id": {"description": "The req_id value returned by the earlier partial response"},
        },
        "required": ["endpoint", "req_id"],
    },
}


_TOOL_EVENT_BREAKDOWN = {
    "name": "clevertap_event_breakdown",
    "description": (
        "Count an event's occurrences grouped by date, hour, event properties, session properties "
        "or profile.platform, with optional event-property filters and a time window — e.g. "
        "views of one campaign after a given time, per platform and hour. Use it when "
        "clevertap_top_property_counts/clevertap_trends can't filter or split finely enough. It "
        "pages through the raw event export server-side and returns only counts; profile fields "
        "other than platform and identifying property names can't be grouped, but other "
        "event/session property values come back verbatim as group keys. Each call stops after ~25 s or max_pages; if truncated=true, call again with next_cursor and "
        "the same arguments and sum the counts. Timestamps are as exported by CleverTap "
        "(YYYYMMDDHHMMSS, account timezone)."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "event_name": {"type": "string", "description": "e.g. Notification Viewed"},
            "from": {"type": "integer", "description": "Start date, YYYYMMDD"},
            "to": {"type": "integer", "description": "End date, YYYYMMDD"},
            "group_by": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    'Fields to group by: "date", "hour", "event_props.<name>" (e.g. '
                    '"event_props.wzrk_id", "event_props.Campaign type"), '
                    '"session_props.<name>", or "profile.platform".'
                ),
            },
            "filters": {
                "type": "array",
                "items": {"type": "object", "additionalProperties": True},
                "description": (
                    'Event-property filters, ANDed, e.g. [{"name": "wzrk_id", "operator": '
                    '"contains", "value": "1796225863"}]. Operators: equals, contains, '
                    "not_contains, in, not_in, exists, not_exists. Only contains narrows the export on "
                    "CleverTap's side; the others are applied while paging, so on busy events also "
                    "add a contains filter (e.g. on wzrk_id) to keep the call fast."
                ),
            },
            "since_ts": {"type": "integer", "description": "Only events at or after this time, YYYYMMDDHHMMSS"},
            "until_ts": {"type": "integer", "description": "Only events before this time, YYYYMMDDHHMMSS"},
            "max_pages": {"type": "integer", "description": f"Export pages to read per call (default 100, max {BREAKDOWN_MAX_PAGES})"},
            "top_n": {"type": "integer", "description": "Groups to return, largest first (default 200). Ignored when the breakdown spans several calls (truncated or resumed): those return every group so the counts can be summed."},
            "cursor": {"type": "string", "description": "next_cursor from a truncated call, to resume"},
        },
        "required": ["group_by"],
    },
}


# --- registration ---------------------------------------------------------------

TOOLS = [
    _TOOL_GET_EVENT_COUNT,
    _TOOL_GET_PROFILE_COUNT,
    _TOOL_REAL_TIME_COUNTS,
    _TOOL_TOP_PROPERTY_COUNTS,
    _TOOL_TRENDS,
    _TOOL_POLL_RESULT,
    _TOOL_EVENT_BREAKDOWN,
]

HANDLERS = {
    "clevertap_get_event_count": lambda env, args: _handle_counts(env, "/1/counts/events.json", args),
    "clevertap_get_profile_count": lambda env, args: _handle_counts(env, "/1/counts/profiles.json", args),
    "clevertap_real_time_counts": _handle_real_time_counts,
    "clevertap_top_property_counts": _handle_top_property_counts,
    "clevertap_trends": _handle_trends,
    "clevertap_poll_result": _handle_poll_result,
    "clevertap_event_breakdown": _handle_event_breakdown,
}

WRITES = frozenset()  # every tool here is a read
