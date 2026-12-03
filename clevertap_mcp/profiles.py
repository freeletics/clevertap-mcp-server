"""User profiles, events, and device tokens — the raw data plane."""

import json
import time

from .config import ENABLED_ID_FIELDS, ID_FIELDS_PHRASE
from .errors import MCPError
from .client import ct_request, is_error
from .config import POLL_INTERVAL, POLL_TIMEOUT

EXPORT_DEFAULT_BATCH = 100  # a chat can't use thousands of records; callers page with the cursor


def _fetch_page(env, path, cursor):
    """GET one export page. Confirmed live: a fresh profiles export answers
    {"status": "fail", "code": 2, "error": "Request still in progress..."} for a while, so retry
    briefly instead of surfacing that as a failure."""
    deadline = time.time() + POLL_TIMEOUT
    resp = ct_request(env, "GET", path, params={"cursor": cursor})
    while resp.get("code") == 2 and time.time() < deadline:
        time.sleep(POLL_INTERVAL)
        resp = ct_request(env, "GET", path, params={"cursor": cursor})
    if resp.get("code") == 2:
        msg = {"status": "pending", "cursor": cursor,
               "note": "CleverTap is still preparing this export. Call again with this cursor in a little while."}
        return json.dumps(msg, indent=2), False
    return json.dumps(resp, indent=2), resp.get("status") == "fail"


def _handle_get_user_profiles(env, args):
    cursor = args.get("cursor")
    if cursor:
        return _fetch_page(env, "/1/profiles.json", cursor)

    email, identity, object_id = args.get("email"), args.get("identity"), args.get("objectId")
    lookups = [v for v in (email, identity, object_id) if v]
    if len(lookups) > 1:
        raise MCPError(-32602, f"Provide only one of {ID_FIELDS_PHRASE}.")
    if lookups:
        params = {}
        if email:
            params["email"] = email
        if identity:
            params["identity"] = identity
        if object_id:
            params["objectId"] = object_id
        resp = ct_request(env, "GET", "/1/profile.json", params=params)
        return json.dumps(resp, indent=2), is_error(resp)

    event_name, from_, to = args.get("event_name"), args.get("from"), args.get("to")
    if not (event_name and from_ and to):
        raise MCPError(
            -32602,
            f"Provide a cursor to continue pagination, or {ID_FIELDS_PHRASE} for a single "
            "profile, or event_name+from+to to look up profiles by event.",
        )
    step1_params = {
        "batch_size": args.get("batch_size", EXPORT_DEFAULT_BATCH),
        "app": str(bool(args.get("app", False))).lower(),
        "events": str(bool(args.get("events", False))).lower(),
        "profile": str(bool(args.get("profile", True))).lower(),
    }
    step1 = ct_request(
        env, "POST", "/1/profiles.json",
        body={"event_name": event_name, "from": from_, "to": to},
        params=step1_params,
    )
    if step1.get("status") != "success" or "cursor" not in step1:
        return json.dumps(step1, indent=2), True
    return _fetch_page(env, "/1/profiles.json", step1["cursor"])


def _handle_upload_user_profiles(env, args):
    records = args.get("records")
    if not isinstance(records, list) or not records:
        raise MCPError(-32602, "records must be a non-empty array")
    if len(records) > 1000:
        raise MCPError(-32602, "Maximum 1000 records allowed per call")
    for record in records:
        record["type"] = "profile"

    confirm = bool(args.get("confirm", False))
    params = None if confirm else {"dryRun": 1}
    resp = ct_request(env, "POST", "/1/upload", body={"d": records}, params=params)

    prefix = (
        ""
        if confirm
        else "DRY RUN (confirm=false) — CleverTap validated this payload with dryRun=1; "
        "nothing was written. Set confirm=true to actually upload these records.\n\n"
    )
    failed = is_error(resp) or bool(resp.get("unprocessed"))
    return prefix + json.dumps(resp, indent=2), failed


def _handle_get_events(env, args):
    cursor = args.get("cursor")
    if cursor:
        return _fetch_page(env, "/1/events.json", cursor)

    event_name, from_, to = args.get("event_name"), args.get("from"), args.get("to")
    if not (event_name and from_ and to):
        raise MCPError(-32602, "Provide a cursor to continue pagination, or event_name+from+to to start.")
    step1_params = {
        "batch_size": args.get("batch_size", EXPORT_DEFAULT_BATCH),
        "app": str(bool(args.get("app", False))).lower(),
        "events": str(bool(args.get("events", False))).lower(),
        "profile": str(bool(args.get("profile", True))).lower(),
    }
    step1 = ct_request(
        env, "POST", "/1/events.json",
        body={"event_name": event_name, "from": from_, "to": to},
        params=step1_params,
    )
    if "cursor" not in step1:
        return json.dumps(step1, indent=2), True
    return _fetch_page(env, "/1/events.json", step1["cursor"])


def _handle_upload_events(env, args):
    records = args.get("records")
    if not isinstance(records, list) or not records:
        raise MCPError(-32602, "records must be a non-empty array")
    if len(records) > 1000:
        raise MCPError(-32602, "Maximum 1000 records allowed per call")
    for record in records:
        record["type"] = "event"

    confirm = bool(args.get("confirm", False))
    params = None if confirm else {"dryRun": 1}
    resp = ct_request(env, "POST", "/1/upload", body={"d": records}, params=params)

    prefix = (
        ""
        if confirm
        else "DRY RUN (confirm=false) — CleverTap validated this payload with dryRun=1; "
        "nothing was written. Set confirm=true to actually upload these records.\n\n"
    )
    failed = is_error(resp) or bool(resp.get("unprocessed"))
    return prefix + json.dumps(resp, indent=2), failed


def _handle_delete_user_profile(env, args):
    identity = args.get("identity")
    guid = args.get("guid")
    if bool(identity) == bool(guid):
        raise MCPError(-32602, "Provide exactly one of identity or guid (not both, not neither)")

    confirm = bool(args.get("confirm", False))
    if not confirm:
        return (
            f"Refused: confirm=false. This would permanently delete profile(s) {identity or guid} "
            "in this environment — processed ~24h after confirmation and cannot be recovered. "
            "Set confirm=true to actually delete.",
            False,
        )
    body = {"identity": identity} if identity else {"guid": guid}
    resp = ct_request(env, "POST", "/1/delete/profiles.json", body=body)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_demerge_user_profile(env, args):
    identities = args.get("identities")
    if not isinstance(identities, list) or not identities:
        raise MCPError(-32602, "identities must be a non-empty array of custom identities (max 100)")
    if len(identities) > 100:
        raise MCPError(-32602, "Maximum 100 identities allowed per request")

    confirm = bool(args.get("confirm", False))
    if not confirm:
        return (
            f"Refused: confirm=false. This would demerge {len(identities)} identity(ies) in this "
            "environment — processed within ~5 minutes during the account's 4-7AM local window, "
            "and may make some event history unreachable. Set confirm=true to actually demerge.",
            False,
        )
    resp = ct_request(env, "POST", "/1/demerge/profiles.json", body={"identities": identities})
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_upload_device_tokens(env, args):
    records = args.get("records")
    if not isinstance(records, list) or not records:
        raise MCPError(-32602, "records must be a non-empty array")
    if len(records) > 1000:
        raise MCPError(-32602, "Maximum 1000 records allowed per call")
    for record in records:
        record["type"] = "token"

    confirm = bool(args.get("confirm", False))
    params = None if confirm else {"dryRun": 1}
    resp = ct_request(env, "POST", "/1/upload", body={"d": records}, params=params)

    prefix = (
        ""
        if confirm
        else "DRY RUN (confirm=false) — CleverTap validated this payload with dryRun=1; "
        "nothing was written. Set confirm=true to actually upload these records.\n\n"
    )
    failed = is_error(resp) or bool(resp.get("unprocessed"))
    return prefix + json.dumps(resp, indent=2), failed


_ID_LOOKUP_PROPS = {
    "email": {"type": "string", "description": "Single-profile lookup by email"},
    "identity": {"type": "string", "description": "Single-profile lookup by identity"},
    "objectId": {"type": "string", "description": "Single-profile lookup by CleverTap objectId"},
}

_TOOL_GET_USER_PROFILES = {
    "name": "clevertap_get_user_profiles",
    "description": (
        f"Fetch CleverTap user profiles. Three modes: (1) pass {ID_FIELDS_PHRASE} "
        "for a single profile; (2) pass event_name+from+to (YYYYMMDD ints) to bulk-fetch "
        "profiles of users who performed that event, cursor-paginated; (3) pass a cursor from "
        "a prior bulk response to continue pagination. Cursors expire after 4 days."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            **{field: _ID_LOOKUP_PROPS[field] for field in ENABLED_ID_FIELDS},
            "event_name": {"type": "string", "description": "Bulk lookup: event users must have performed"},
            "from": {"type": "integer", "description": "Bulk lookup: start date, YYYYMMDD"},
            "to": {"type": "integer", "description": "Bulk lookup: end date, YYYYMMDD"},
            "batch_size": {"type": "integer", "description": "Records per page, max 5000 (default 100)"},
            "app": {"type": "boolean", "description": "Include app/device fields (default false)"},
            "events": {"type": "boolean", "description": "Include per-user event summaries (default false; very large — ~2.7 MB per page)"},
            "profile": {"type": "boolean", "description": "Include custom profile properties (default true)"},
            "cursor": {"type": "string", "description": "Cursor from a previous bulk response, to continue paging"},
        },
    },
}


_TOOL_UPLOAD_USER_PROFILES = {
    "name": "clevertap_upload_user_profiles",
    "description": (
        "Create or update CleverTap user profiles (max 1000 records per call). Each record must "
        "identify the user via identity, FBID, GPID, or objectId, plus a profileData object of "
        "properties to set. WRITE TOOL: by default (confirm=false) this only runs CleverTap's "
        "dryRun validation — it checks the payload but writes nothing. Set confirm=true to actually "
        "upload."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "records": {
                "type": "array",
                "maxItems": 1000,
                "items": {"type": "object", "additionalProperties": True},
                "description": (
                    "Array of profile records, e.g. "
                    '{"identity": "user123", "profileData": {"Name": "Jack", "Email": "jack@example.com"}}. '
                    "The 'type' field is set automatically."
                ),
            },
            "confirm": {
                "type": "boolean",
                "description": "Must be true to actually write. Default false runs a dry-run validation only.",
            },
        },
        "required": ["records"],
    },
}


_TOOL_GET_EVENTS = {
    "name": "clevertap_get_events",
    "description": (
        "Fetch (export) CleverTap user events. Pass event_name+from+to (YYYYMMDD ints) to start a "
        "cursor-paginated export, or pass a cursor from a prior response to continue. A cursor "
        "expires after 4 hours or 1 hour of inactivity. Notification Sent/Bounce/Control-Group/"
        "Rendered events are not exportable via this endpoint."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "event_name": {"type": "string", "description": "Event type to export"},
            "from": {"type": "integer", "description": "Start date, YYYYMMDD"},
            "to": {"type": "integer", "description": "End date, YYYYMMDD"},
            "batch_size": {"type": "integer", "description": "Records per page, max 5000 (default 100)"},
            "app": {"type": "boolean", "description": "Include app/device fields (default false)"},
            "events": {"type": "boolean", "description": "Include per-user event summaries (default false; very large — ~2.7 MB per page)"},
            "profile": {"type": "boolean", "description": "Include custom profile properties (default true)"},
            "cursor": {"type": "string", "description": "Cursor from a previous response, to continue paging"},
        },
    },
}


_TOOL_UPLOAD_EVENTS = {
    "name": "clevertap_upload_events",
    "description": (
        "Upload user events to CleverTap (max 1000 records per call). Each record must identify "
        "the user via identity, FBID, GPID, or objectId, plus evtName and optional evtData/ts "
        "(Unix seconds; defaults to now). WRITE TOOL: by default (confirm=false) this only runs "
        "CleverTap's dryRun validation — it checks the payload but writes nothing. Set confirm=true "
        "to actually upload."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "records": {
                "type": "array",
                "maxItems": 1000,
                "items": {"type": "object", "additionalProperties": True},
                "description": (
                    'Array of event records, e.g. {"identity": "user123", "evtName": "Product Viewed", '
                    '"evtData": {"Product name": "Widget"}}. The \'type\' field is set automatically.'
                ),
            },
            "confirm": {
                "type": "boolean",
                "description": "Must be true to actually write. Default false runs a dry-run validation only.",
            },
        },
        "required": ["records"],
    },
}


_TOOL_DELETE_USER_PROFILE = {
    "name": "clevertap_delete_user_profile",
    "description": (
        "Permanently delete one or more user profiles by identity or guid (objectId), max 100 "
        "per call — exactly one of identity/guid, each a string or array of strings. Processed "
        "~24h after confirmation; cannot be recovered afterward. WRITE TOOL: by default "
        "(confirm=false) this refuses and makes no API call. Set confirm=true to actually delete."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "identity": {"description": "Custom identity string, or array of strings (max 100)"},
            "guid": {"description": "CleverTap objectId string, or array of strings (max 100)"},
            "confirm": {"type": "boolean", "description": "Must be true to actually delete."},
        },
    },
}


_TOOL_DEMERGE_USER_PROFILE = {
    "name": "clevertap_demerge_user_profile",
    "description": (
        "Split a merged profile back into standalone profiles by unlinking custom identities "
        "(array, max 100 — objectId/guid not accepted here). Processed within ~5 minutes during "
        "the account's 4-7AM local-timezone window; may make some event history unreachable "
        "afterward. WRITE TOOL: by default (confirm=false) this refuses and makes no API call. "
        "Set confirm=true to actually demerge."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "identities": {
                "type": "array", "items": {"type": "string"}, "maxItems": 100,
                "description": "Custom identities to demerge",
            },
            "confirm": {"type": "boolean", "description": "Must be true to actually demerge."},
        },
        "required": ["identities"],
    },
}


_TOOL_UPLOAD_DEVICE_TOKENS = {
    "name": "clevertap_upload_device_tokens",
    "description": (
        "Attach push/web-push device tokens to profiles (max 1000 records per call), via the "
        "same /1/upload endpoint as clevertap_upload_events/upload_user_profiles but with "
        "type='token'. Each record needs objectId (the only accepted identifier — identity/FBID/"
        "GPID are not) and tokenData: {id, type} where type is one of apns/fcm/gcm/chrome/wns/mpns "
        "(chrome tokens should also include tokenData.keys.{p256dh,auth} or push delivery will "
        "silently fail). WRITE TOOL: by default (confirm=false) this only runs CleverTap's dryRun "
        "validation — it checks the payload but writes nothing. Set confirm=true to actually upload."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "records": {
                "type": "array", "maxItems": 1000,
                "items": {"type": "object", "additionalProperties": True},
                "description": 'e.g. {"objectId": "abc123", "tokenData": {"id": "<token>", "type": "fcm"}}',
            },
            "confirm": {"type": "boolean", "description": "Must be true to actually write. Default false runs a dry-run validation only."},
        },
        "required": ["records"],
    },
}


# --- registration ---------------------------------------------------------------

TOOLS = [
    _TOOL_GET_USER_PROFILES,
    _TOOL_UPLOAD_USER_PROFILES,
    _TOOL_GET_EVENTS,
    _TOOL_UPLOAD_EVENTS,
    _TOOL_DELETE_USER_PROFILE,
    _TOOL_DEMERGE_USER_PROFILE,
    _TOOL_UPLOAD_DEVICE_TOKENS,
]

HANDLERS = {
    "clevertap_get_user_profiles": _handle_get_user_profiles,
    "clevertap_upload_user_profiles": _handle_upload_user_profiles,
    "clevertap_get_events": _handle_get_events,
    "clevertap_upload_events": _handle_upload_events,
    "clevertap_delete_user_profile": _handle_delete_user_profile,
    "clevertap_demerge_user_profile": _handle_demerge_user_profile,
    "clevertap_upload_device_tokens": _handle_upload_device_tokens,
}

WRITES = frozenset(
    {
        "clevertap_delete_user_profile",
        "clevertap_demerge_user_profile",
        "clevertap_upload_device_tokens",
        "clevertap_upload_events",
        "clevertap_upload_user_profiles",
    }
)
