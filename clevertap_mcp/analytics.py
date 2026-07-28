"""Counts, trends, and the async req_id poller. Read-only by nature."""

import json

from .errors import MCPError
from .config import POLLABLE_PATHS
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


# --- registration ---------------------------------------------------------------

TOOLS = [
    _TOOL_GET_EVENT_COUNT,
    _TOOL_GET_PROFILE_COUNT,
    _TOOL_REAL_TIME_COUNTS,
    _TOOL_TOP_PROPERTY_COUNTS,
    _TOOL_TRENDS,
    _TOOL_POLL_RESULT,
]

HANDLERS = {
    "clevertap_get_event_count": lambda env, args: _handle_counts(env, "/1/counts/events.json", args),
    "clevertap_get_profile_count": lambda env, args: _handle_counts(env, "/1/counts/profiles.json", args),
    "clevertap_real_time_counts": _handle_real_time_counts,
    "clevertap_top_property_counts": _handle_top_property_counts,
    "clevertap_trends": _handle_trends,
    "clevertap_poll_result": _handle_poll_result,
}

WRITES = frozenset()  # every tool here is a read
