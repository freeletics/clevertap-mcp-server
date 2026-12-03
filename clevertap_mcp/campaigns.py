"""Campaigns and outbound messaging. The blast radius lives here — these tools can
reach real users on real devices."""

import json

from .errors import MCPError, int_arg
from .config import ENABLED_ID_FIELDS, SEND_MESSAGE_PATHS
from .client import ct_request, is_error

# Recipient-targeting examples for the two messaging tools below. FBID is a distinct
# identifier CleverTap doesn't gate behind the Settings > User Identity toggle this account
# config filters (see config.py), so it always stays in send_message's example regardless of
# ENABLED_ID_FIELDS. objectId keeps its own casing (not Title-cased) in both, matching the
# actual JSON key CleverTap expects.
_send_message_to_parts = []
if "identity" in ENABLED_ID_FIELDS:
    _send_message_to_parts.append('"Identity": ["user123"]')
if "email" in ENABLED_ID_FIELDS:
    _send_message_to_parts.append('"Email": ["a@b.com"]')
_send_message_to_parts.append('"FBID": [...]')
if "objectId" in ENABLED_ID_FIELDS:
    _send_message_to_parts.append('"objectId": [...]')
_SEND_MESSAGE_TO_EXAMPLE = "{" + ", ".join(_send_message_to_parts) + "}"

_trigger_ext_to_parts = []
if "identity" in ENABLED_ID_FIELDS:
    _trigger_ext_to_parts.append('"identity": [...]')
if "email" in ENABLED_ID_FIELDS:
    _trigger_ext_to_parts.append('"email": ["a@b.com"]')
if "objectId" in ENABLED_ID_FIELDS:
    _trigger_ext_to_parts.append('"objectId": [...]')
_TRIGGER_EXTERNAL_TO_EXAMPLE = "{" + ", ".join(_trigger_ext_to_parts) + "}"


def _handle_get_campaigns(env, args):
    from_, to = args.get("from"), args.get("to")
    if not (from_ and to):
        raise MCPError(-32602, "from and to are required (YYYYMMDD integers)")
    resp = ct_request(env, "POST", "/1/targets/list.json", body={"from": from_, "to": to})
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_get_campaign_report(env, args):
    campaign_id = args.get("id")
    if not campaign_id:
        raise MCPError(-32602, "id is required")
    resp = ct_request(env, "POST", "/1/targets/result.json", body={"id": campaign_id})
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_get_message_reports(env, args):
    from_, to = args.get("from"), args.get("to")
    if not (from_ and to):
        raise MCPError(-32602, "from and to are required (YYYYMMDD strings)")
    body = {"from": str(from_), "to": str(to)}
    for key in ("channel", "delivery", "status", "message_type", "label"):
        if args.get(key):
            body[key] = args[key]
    if "daily" in args:
        body["daily"] = bool(args["daily"])
    resp = ct_request(env, "POST", "/1/message/report.json", body=body)
    messages = resp.get("messages")
    if isinstance(messages, list) and (args.get("name_contains") or args.get("compact") or args.get("status")):
        # The report API has no name filter, and a year of campaigns is several hundred KB.
        needle = str(args.get("name_contains") or "").lower()
        messages = [m for m in messages if needle in str(m.get("message_name", "")).lower()]
        # Confirmed live: CleverTap silently ignores status=["draft"] and returns every status
        # ("scheduled" is honoured), so enforce the status filter here too.
        if args.get("status"):
            status = args["status"] if isinstance(args["status"], list) else [args["status"]]
            wanted = {str(x).lower() for x in status}
            messages = [m for m in messages if str(m.get("status", "")).lower() in wanted]
        if args.get("compact"):
            messages = [_compact_message(m) for m in messages]
        resp = {**resp, "messages": messages, "total_results": len(messages)}
    return json.dumps(resp, indent=2), is_error(resp)


def _compact_message(m):
    totals = {}
    for row in m.get("data") or []:
        for k in ("sent", "viewed", "clicked"):
            if isinstance(row.get(k), (int, float)):
                totals[k] = totals.get(k, 0) + row[k]
    keys = ("message id", "message_name", "channel", "status", "start_date")
    return {**{k: m.get(k) for k in keys}, **totals}


def _handle_create_campaign(env, args):
    payload = args.get("payload")
    if not isinstance(payload, dict) or not payload:
        raise MCPError(
            -32602,
            "payload (object) is required — see the clevertap://reference resource for the "
            "Create Campaign request shape",
        )
    confirm = bool(args.get("confirm", False))
    payload = dict(payload)
    prefix = ""
    if not confirm:
        payload["estimate_only"] = True
        prefix = (
            "DRY RUN (confirm=false) — estimate_only was forced to true. This only returns an "
            "estimated reach; no campaign was created. Set confirm=true to actually create it.\n\n"
        )
    resp = ct_request(env, "POST", "/1/targets/create.json", body=payload)
    return prefix + json.dumps(resp, indent=2), is_error(resp)


def _handle_stop_campaign(env, args):
    campaign_id = args.get("id")
    if not campaign_id:
        raise MCPError(-32602, "id is required")
    confirm = bool(args.get("confirm", False))
    if not confirm:
        return (
            f"Refused: confirm=false. This would stop campaign id={campaign_id} in this "
            "environment. Stopping is not reversible — messages already sent are not recalled. "
            "Set confirm=true to actually stop it.",
            False,
        )
    resp = ct_request(env, "POST", "/1/targets/stop.json", body={"id": campaign_id})
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_send_message(env, args):
    channel = args.get("channel")
    path = SEND_MESSAGE_PATHS.get(channel)
    if not path:
        raise MCPError(-32602, "channel must be one of: " + ", ".join(SEND_MESSAGE_PATHS))
    to = args.get("to")
    content = args.get("content")
    if not isinstance(to, dict) or not to:
        raise MCPError(-32602, "to (object with FBID/Email/Identity/objectId arrays) is required")
    if not isinstance(content, dict) or not content:
        raise MCPError(-32602, "content is required")

    recipient_count = sum(len(v) for v in to.values() if isinstance(v, list))
    confirm = bool(args.get("confirm", False))
    if not confirm:
        return (
            f"Refused: confirm=false. This would send a real {channel} message to "
            f"{recipient_count} recipient(s) in this environment. Set confirm=true to actually send.",
            False,
        )

    payload = {"to": to, "content": content}
    for key in (
        "tag_group", "campaign_id", "provider_nick_name", "respect_frequency_caps",
        "send_email_to_opted_out_users", "respect_communication_preference", "message_id",
    ):
        if key in args:
            payload[key] = args[key]
    if isinstance(args.get("extra"), dict):
        payload.update(args["extra"])

    resp = ct_request(env, "POST", path, body=payload)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_trigger_external_campaign(env, args):
    to = args.get("to")
    campaign_ids = args.get("campaign_ids")
    external_trigger = args.get("external_trigger")
    if not isinstance(to, dict) or not to:
        raise MCPError(-32602, "to (object with email/identity/objectId arrays) is required")
    if not isinstance(campaign_ids, list) or not campaign_ids or len(campaign_ids) > 5:
        raise MCPError(-32602, "campaign_ids must be a non-empty array of 1-5 campaign IDs")
    if not isinstance(external_trigger, dict) or not external_trigger:
        raise MCPError(-32602, "external_trigger (personalization key-value map) is required")

    multi = len(campaign_ids) > 1
    if multi and not env["token"]:
        return (
            f"Cannot trigger multiple campaigns: {env['label']} has no CLEVERTAP_TOKEN "
            "configured. CleverTap requires the X-CleverTap-Token header (a separate credential "
            "from Account-Id/Passcode — likely the dashboard's Settings > Projects \"Project Token\", "
            "unconfirmed by CleverTap's own docs) for multi-campaign external triggers. Add that "
            "secret, or pass a single campaign_id to use the single-campaign endpoint, which doesn't "
            "need it.",
            True,
        )

    confirm = bool(args.get("confirm", False))
    if not confirm:
        recipient_count = sum(len(v) for v in to.values() if isinstance(v, list))
        return (
            f"Refused: confirm=false. This would trigger campaign(s) {campaign_ids} for "
            f"{recipient_count} recipient(s) in this environment. Set confirm=true to actually trigger.",
            False,
        )

    extra_headers = {"X-CleverTap-Token": env["token"]} if env["token"] else None
    if multi:
        path = "/2/send/externaltrigger.json"
        payload = {"to": to, "campaign_id_list": campaign_ids, "ExternalTrigger": external_trigger}
    else:
        path = "/1/send/externaltrigger.json"
        payload = {"to": to, "campaign_id": str(campaign_ids[0]), "ExternalTrigger": external_trigger}

    resp = ct_request(env, "POST", path, body=payload, extra_headers=extra_headers)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_trigger_bulletin(env, args):
    business_event, name, properties, c_by = (
        args.get("business_event"), args.get("name"), args.get("properties"), args.get("c_by")
    )
    if not (business_event and name and isinstance(properties, dict) and c_by):
        raise MCPError(-32602, "business_event, name, properties (object), and c_by are required")
    when = args.get("when", "now")

    confirm = bool(args.get("confirm", False))
    if not confirm:
        return (
            f"Refused: confirm=false. This would raise business event '{business_event}' and "
            f"trigger the '{name}' Bulletin campaign in this environment. Set confirm=true to "
            "actually trigger it.",
            False,
        )
    body = {"business_event": business_event, "name": name, "properties": properties, "c-by": c_by, "when": when}
    resp = ct_request(env, "POST", "/1/targets/trigger.json", body=body)
    return json.dumps(resp, indent=2), is_error(resp)


_TOOL_GET_CAMPAIGNS = {
    "name": "clevertap_get_campaigns",
    "description": (
        "List ONLY campaigns created via the CleverTap API whose scheduled start time falls within "
        "a date range. Campaigns built in the CleverTap dashboard (usually most of them) and "
        "drafts are NOT returned — an empty result does not mean no campaigns exist. To find "
        "campaigns by channel, status (draft, scheduled, running, …) or name, use "
        "clevertap_get_message_reports instead. Returns id, name, scheduled_on, and status — use "
        "the id with clevertap_get_campaign_report for detailed metrics."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "from": {"type": "integer", "description": "Start date, YYYYMMDD"},
            "to": {"type": "integer", "description": "End date, YYYYMMDD"},
        },
        "required": ["from", "to"],
    },
}


_TOOL_GET_CAMPAIGN_REPORT = {
    "name": "clevertap_get_campaign_report",
    "description": (
        "Get delivery metrics (sent, clicked) for one API-created campaign by id, once it has "
        "completed (otherwise: 'This target hasn't been completed'). Find the id via "
        "clevertap_get_campaigns. For campaigns built in the dashboard, use "
        "clevertap_get_message_reports (sent/viewed/clicked) or clevertap_event_breakdown "
        "(views over time, per platform) instead."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"id": {"type": "integer", "description": "Campaign id"}},
        "required": ["id"],
    },
}


_TOOL_GET_MESSAGE_REPORTS = {
    "name": "clevertap_get_message_reports",
    "description": (
        "List messages/campaigns within a date range (matched by start date), including ones "
        "built in the CleverTap dashboard and drafts, with name, channel, status and delivery "
        "metrics (sent, viewed, clicked). This is the tool for questions like 'scheduled push "
        "campaigns' or 'drafts about X'. Filter by channel, delivery type, status (draft, "
        "scheduled, running, stopped, completed), message_type or label; name_contains filters "
        "by name. Wide ranges can return hundreds of campaigns: use name_contains and/or "
        "compact=true to keep the response small."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "from": {"type": "string", "description": "Start date, YYYYMMDD"},
            "to": {"type": "string", "description": "End date, YYYYMMDD"},
            "channel": {
                "type": "array", "items": {"type": "string"},
                "description": "e.g. push, email, sms, inapp, webhooks, browser, web_pop_up",
            },
            "delivery": {
                "type": "array", "items": {"type": "string"},
                "description": "e.g. one_time, inaction, action, recurring, property_time, api, multiple_dates",
            },
            "status": {
                "type": "array", "items": {"type": "string"},
                "description": "e.g. scheduled, running, stopped, completed",
            },
            "message_type": {"type": "array", "items": {"type": "string"}, "description": "single, ab, message_on_user_property"},
            "label": {"type": "array", "items": {"type": "string"}},
            "daily": {"type": "boolean", "description": "Day-wise split instead of one aggregate entry (default false)"},
            "name_contains": {"type": "string", "description": "Only campaigns whose name contains this text (case-insensitive)"},
            "compact": {
                "type": "boolean",
                "description": "Return only id, name, channel, status, start_date and totals per campaign (default false)",
            },
        },
        "required": ["from", "to"],
    },
}


_TOOL_CREATE_CAMPAIGN = {
    "name": "clevertap_create_campaign",
    "description": (
        "Create (or preview) a CleverTap campaign — push, webpush, email, sms, whatsapp, webhook, "
        "or app-inbox (target_mode=notificationinbox). No other target_mode exists via this API. "
        "payload must include at minimum name, target_mode, where (event/date/profile targeting, "
        "or {} for the whole user base), content, and when ('now', a schedule object, or a "
        "recurrence object) — see the clevertap://reference resource for full field docs and "
        "per-channel example payloads. draft:true and Liquid personalization are only confirmed "
        "by CleverTap's docs for target_mode='push'; email support for these is UNVERIFIED — test "
        "empirically before relying on it for email campaigns. WRITE TOOL: by default "
        "(confirm=false) estimate_only is forced to true, which only returns an audience-size "
        "estimate and creates nothing. Set confirm=true to actually create the campaign."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "payload": {
                "type": "object",
                "additionalProperties": True,
                "description": "Full Create Campaign request body (name, target_mode, where, content, when, and any optional fields)",
            },
            "confirm": {
                "type": "boolean",
                "description": "Must be true to actually create the campaign. Default false forces estimate_only=true.",
            },
        },
        "required": ["payload"],
    },
}


_TOOL_STOP_CAMPAIGN = {
    "name": "clevertap_stop_campaign",
    "description": (
        "Stop a scheduled or running campaign by id. Not reversible — messages already sent are "
        "not recalled. WRITE TOOL: by default (confirm=false) this refuses and makes no API call. "
        "Set confirm=true to actually stop it."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "description": "Campaign id"},
            "confirm": {"type": "boolean", "description": "Must be true to actually stop the campaign."},
        },
        "required": ["id"],
    },
}


_TOOL_SEND_MESSAGE = {
    "name": "clevertap_send_message",
    "description": (
        "Send a message directly to specific users identified by FBID/Email/Identity/objectId "
        "(max 1000 per call) — unlike clevertap_create_campaign, this does NOT target an "
        "event/property segment. Distinct endpoint per channel. For WhatsApp, content.message_type "
        "must be 'template' (with content.template.{template_name,language,header,body,buttons}) "
        "or 'freeform' (with content.freeform.body); provider_nick_name is required for WhatsApp "
        "and SMS. WRITE TOOL: by default (confirm=false) this refuses and makes no API call — "
        "there is no native dry-run for this endpoint. Set confirm=true to actually send."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "channel": {"type": "string", "enum": list(SEND_MESSAGE_PATHS), "description": "Which channel to send on"},
            "to": {
                "type": "object", "additionalProperties": True,
                "description": f"Recipient identifiers, e.g. {_SEND_MESSAGE_TO_EXAMPLE}",
            },
            "content": {
                "type": "object", "additionalProperties": True,
                "description": "Channel-specific content — see tool description and clevertap://reference for per-channel shape",
            },
            "tag_group": {"type": "string", "description": "Groups this send's stats on the dashboard (alternative to campaign_id)"},
            "campaign_id": {"type": "integer", "description": "Attributes this send's stats to an existing campaign (alternative to tag_group)"},
            "provider_nick_name": {"type": "string", "description": "Required for WhatsApp and SMS"},
            "respect_frequency_caps": {"type": "boolean"},
            "send_email_to_opted_out_users": {"type": "boolean", "description": "Email only"},
            "respect_communication_preference": {"type": "boolean", "description": "WhatsApp only"},
            "message_id": {"type": "string", "description": "WhatsApp only, required, max 8 characters"},
            "extra": {"type": "object", "additionalProperties": True, "description": "Any other fields, e.g. platform_specific for push/webpush"},
            "confirm": {"type": "boolean", "description": "Must be true to actually send."},
        },
        "required": ["channel", "to", "content"],
    },
}


_TOOL_TRIGGER_EXTERNAL_CAMPAIGN = {
    "name": "clevertap_trigger_external_campaign",
    "description": (
        "Trigger one or more pre-built 'External Trigger' campaigns (Public Beta CleverTap "
        "feature) for specific users, with personalization data. Pass 1 campaign_id for the "
        "single-campaign endpoint, or 2-5 for the multi-campaign endpoint (requires a separate "
        "X-CleverTap-Token credential to be configured — see clevertap://reference). "
        "WRITE TOOL: by default (confirm=false) this refuses and makes no API call. "
        "Set confirm=true to actually trigger."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "to": {
                "type": "object", "additionalProperties": True,
                "description": f"Recipient identifiers, e.g. {_TRIGGER_EXTERNAL_TO_EXAMPLE}",
            },
            "campaign_ids": {
                "type": "array", "items": {}, "minItems": 1, "maxItems": 5,
                "description": "1-5 campaign IDs to trigger",
            },
            "external_trigger": {
                "type": "object", "additionalProperties": True,
                "description": "Personalization key-value map for the campaign content",
            },
            "confirm": {"type": "boolean", "description": "Must be true to actually trigger."},
        },
        "required": ["to", "campaign_ids", "external_trigger"],
    },
}


_TOOL_TRIGGER_BULLETIN = {
    "name": "clevertap_trigger_bulletin",
    "description": (
        "Raise a business event that triggers a pre-configured Bulletin campaign on the "
        "dashboard. Event keys are limited to 120 characters; property values must be strings, "
        "limited to 512 bytes. WRITE TOOL: by default (confirm=false) this refuses and makes no "
        "API call. Set confirm=true to actually trigger."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "business_event": {"type": "string", "description": "The business event that triggers the Bulletin"},
            "name": {"type": "string", "description": "Name of the Bulletin"},
            "properties": {"type": "object", "additionalProperties": {"type": "string"}, "description": "String-valued event properties"},
            "c_by": {"type": "string", "description": "Creator identifier, e.g. an email"},
            "when": {"type": "string", "description": "'now' or a Unix timestamp string (default 'now')"},
            "confirm": {"type": "boolean", "description": "Must be true to actually trigger."},
        },
        "required": ["business_event", "name", "properties", "c_by"],
    },
}


# --- registration ---------------------------------------------------------------

def _handle_list_content_blocks(env, args):
    params = {k: args[k] for k in ("createdAtFrom", "createdAtTo", "updatedFrom", "updatedTo") if args.get(k)}
    params["pageNumber"] = int_arg(args, "pageNumber", 1)
    # Each block carries its full content (often email HTML), so keep the default page small.
    params["pageSize"] = min(int_arg(args, "pageSize", 10), 100)
    resp = ct_request(env, "GET", "/v1/contentBlock/list", params=params)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_get_content_block(env, args):
    if not args.get("id"):
        raise MCPError(-32602, "id is required")
    resp = ct_request(env, "GET", "/v1/contentBlock/info", params={"id": int_arg(args, "id", None)})
    return json.dumps(resp, indent=2), is_error(resp)


_TOOL_LIST_CONTENT_BLOCKS = {
    "name": "clevertap_list_content_blocks",
    "description": (
        "List content blocks — reusable snippets (text, HTML, images) shared across email and "
        "other campaigns — newest first, paginated. Optionally filter by created/updated time. "
        "Use clevertap_get_content_block for one block's full content."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "createdAtFrom": {"type": "string", "description": "ISO 8601, e.g. 2026-12-01T00:00:00Z"},
            "createdAtTo": {"type": "string", "description": "ISO 8601"},
            "updatedFrom": {"type": "string", "description": "ISO 8601"},
            "updatedTo": {"type": "string", "description": "ISO 8601"},
            "pageNumber": {"type": "integer", "description": "Page, starting at 1 (default 1)"},
            "pageSize": {"type": "integer", "description": "Blocks per page, max 100 (default 10). Each block includes its full content."},
        },
    },
}


_TOOL_GET_CONTENT_BLOCK = {
    "name": "clevertap_get_content_block",
    "description": "Get one content block by its numeric id, including its content.",
    "inputSchema": {
        "type": "object",
        "properties": {"id": {"type": "integer", "description": "Content block id"}},
        "required": ["id"],
    },
}


TOOLS = [
    _TOOL_GET_CAMPAIGNS,
    _TOOL_GET_CAMPAIGN_REPORT,
    _TOOL_GET_MESSAGE_REPORTS,
    _TOOL_LIST_CONTENT_BLOCKS,
    _TOOL_GET_CONTENT_BLOCK,
    _TOOL_CREATE_CAMPAIGN,
    _TOOL_STOP_CAMPAIGN,
    _TOOL_SEND_MESSAGE,
    _TOOL_TRIGGER_EXTERNAL_CAMPAIGN,
    _TOOL_TRIGGER_BULLETIN,
]

HANDLERS = {
    "clevertap_get_campaigns": _handle_get_campaigns,
    "clevertap_get_campaign_report": _handle_get_campaign_report,
    "clevertap_get_message_reports": _handle_get_message_reports,
    "clevertap_list_content_blocks": _handle_list_content_blocks,
    "clevertap_get_content_block": _handle_get_content_block,
    "clevertap_create_campaign": _handle_create_campaign,
    "clevertap_stop_campaign": _handle_stop_campaign,
    "clevertap_send_message": _handle_send_message,
    "clevertap_trigger_external_campaign": _handle_trigger_external_campaign,
    "clevertap_trigger_bulletin": _handle_trigger_bulletin,
}

WRITES = frozenset(
    {
        "clevertap_create_campaign",
        "clevertap_send_message",
        "clevertap_stop_campaign",
        "clevertap_trigger_bulletin",
        "clevertap_trigger_external_campaign",
    }
)
