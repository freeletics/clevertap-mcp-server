"""Wallet balances, vouchers, and coupons. wallet_debit_credit moves real value."""

import json

from .config import ENABLED_ID_FIELDS, ID_FIELDS_PHRASE
from .errors import MCPError
from .client import ct_request, is_error


def _handle_wallet_debit_credit(env, args):
    identity, wallet_id, points, txn_type = (
        args.get("identity"), args.get("wallet_id"), args.get("points"), args.get("transaction_type")
    )
    if not (identity and wallet_id and points and txn_type in ("DEBIT", "CREDIT")):
        raise MCPError(
            -32602,
            "identity, wallet_id, points (positive number), and transaction_type "
            "(DEBIT or CREDIT) are required",
        )

    confirm = bool(args.get("confirm", False))
    if not confirm:
        return (
            f"Refused: confirm=false. This would {txn_type} {points} points on wallet {wallet_id} "
            f"for identity {identity} in this environment. Set confirm=true to actually apply it.",
            False,
        )
    body = {"points": points, "transactionType": txn_type}
    for key, api_key in (
        ("description", "description"), ("bucket_type", "bucketType"),
        ("activation_duration", "activationDuration"), ("expiry_duration", "expiryDuration"),
        ("order_id", "orderId"), ("sale_channel", "saleChannel"), ("sale_amount", "saleAmount"),
        ("location_id", "locationId"), ("metadata", "metadata"),
    ):
        if args.get(key) is not None:
            body[api_key] = args[key]
    resp = ct_request(
        env, "POST", "/1/promo/creditDebit", params={"identity": identity, "walletId": wallet_id}, body=body
    )
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_get_wallet_details(env, args):
    identity, email, object_id = args.get("identity"), args.get("email"), args.get("objectId")
    if not (identity or email or object_id):
        raise MCPError(-32602, f"Provide one of {ID_FIELDS_PHRASE}")
    params = {}
    if object_id:
        params["objectId"] = object_id
    if email:
        params["email"] = email
    if identity:
        params["identity"] = identity
    resp = ct_request(env, "GET", "/1/promo/wallets", params=params)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_get_wallet_transactions(env, args):
    identity, wallet_id = args.get("identity"), args.get("wallet_id")
    if not (identity and wallet_id):
        raise MCPError(-32602, "identity and wallet_id are required")
    params = {"identity": identity, "walletId": wallet_id}
    for key, api_key in (
        ("page", "page"), ("type", "type"), ("txn_source", "txnSource"),
        ("sale_channel", "saleChannel"), ("campaign_id", "campaignId"),
        ("order_id", "orderId"), ("location_id", "locationId"), ("from", "from"), ("to", "to"),
    ):
        if args.get(key) is not None:
            params[api_key] = args[key]
    resp = ct_request(env, "GET", "/1/promo/transactions", params=params)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_fetch_voucher(env, args):
    identity = args.get("identity")
    if not identity:
        raise MCPError(-32602, "identity is required")
    params = {"identity": identity}
    if args.get("page"):
        params["page"] = args["page"]
    resp = ct_request(env, "GET", "/1/promo/vouchers", params=params)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_fetch_coupon(env, args):
    params = {}
    for key in ("identity", "metadata_key", "metadata_value", "condition"):
        if args.get(key):
            params[key] = args[key]
    body = {}
    if args.get("coupon_code"):
        body["couponCode"] = args["coupon_code"]
    if isinstance(args.get("order"), dict):
        body["order"] = args["order"]
    resp = ct_request(env, "POST", "/1/promo/coupons", params=params or None, body=body)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_validate_coupon(env, args):
    coupon_code, order = args.get("coupon_code"), args.get("order")
    if not (coupon_code and isinstance(order, dict)):
        raise MCPError(-32602, "coupon_code and order (object with orderId/saleAmount/items) are required")
    params = {"identity": args["identity"]} if args.get("identity") else None
    body = {"couponCode": coupon_code, "order": order}
    resp = ct_request(env, "POST", "/1/promo/coupons/validate", params=params, body=body)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_redeem_or_revert_coupon(env, args):
    coupon_code, order, action, identity = (
        args.get("coupon_code"), args.get("order"), args.get("action"), args.get("identity")
    )
    if action not in ("redeem", "revert"):
        raise MCPError(-32602, "action must be 'redeem' or 'revert'")
    if not (coupon_code and isinstance(order, dict)):
        raise MCPError(-32602, "coupon_code and order (object) are required")
    if not identity:
        raise MCPError(-32602, "identity is required")
    coupon_id = args.get("coupon_id")
    if action == "revert" and not coupon_id:
        raise MCPError(-32602, "coupon_id is required when action='revert'")

    confirm = bool(args.get("confirm", False))
    if not confirm:
        return (
            f"Refused: confirm=false. This would {action} coupon '{coupon_code}' for identity "
            f"{identity} in this environment. Set confirm=true to actually {action} it.",
            False,
        )
    body = {"couponCode": coupon_code, "order": order}
    if coupon_id:
        body["couponId"] = coupon_id
    resp = ct_request(
        env, "POST", "/1/promo/coupons/apply", params={"identity": identity, "type": action}, body=body
    )
    return json.dumps(resp, indent=2), is_error(resp)


_TOOL_WALLET_DEBIT_CREDIT = {
    "name": "clevertap_wallet_debit_credit",
    "description": (
        "Debit or credit loyalty-wallet points for a user. points must be positive regardless of "
        "direction (transaction_type selects DEBIT vs CREDIT); bucket_type=PENDING only applies "
        "to CREDIT (DEBIT against PENDING errors). WRITE TOOL: by default (confirm=false) this "
        "refuses and makes no API call. Set confirm=true to actually apply it."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "identity": {"type": "string"},
            "wallet_id": {"type": "integer"},
            "points": {"type": "number", "description": "Always positive — sign is determined by transaction_type"},
            "transaction_type": {"type": "string", "enum": ["DEBIT", "CREDIT"]},
            "description": {"type": "string"},
            "bucket_type": {"type": "string", "enum": ["ACTIVE", "PENDING"], "description": "CREDIT only; defaults to ACTIVE"},
            "activation_duration": {"type": "string", "description": "PENDING bucket only, format 'Xw Xd Xh Xm', e.g. '2d 3h'"},
            "expiry_duration": {"type": "string", "description": "Format 'Xw Xd Xh Xm Xy', e.g. '1w 2d'"},
            "order_id": {"type": "string"},
            "sale_channel": {"type": "string"},
            "sale_amount": {"type": "number"},
            "location_id": {"type": "string"},
            "metadata": {"type": "object", "additionalProperties": True, "description": "Do not send an empty object"},
            "confirm": {"type": "boolean", "description": "Must be true to actually apply the transaction."},
        },
        "required": ["identity", "wallet_id", "points", "transaction_type"],
    },
}


# CleverTap's own priority when more than one is given is objectId, then email, then identity
# — a different order from ID_FIELDS_PHRASE's display order, so kept separate.
_wallet_priority = [f for f in ("objectId", "email", "identity") if f in ENABLED_ID_FIELDS]
_wallet_priority_note = (
    f" ({_wallet_priority[0]} takes priority if more than one given, then "
    + ", then ".join(_wallet_priority[1:]) + ")"
) if len(_wallet_priority) > 1 else ""

_TOOL_GET_WALLET_DETAILS = {
    "name": "clevertap_get_wallet_details",
    "description": (
        "Get a user's wallet(s) — balances, points name, redeemed/credited/promised/expired "
        f"totals. Provide {ID_FIELDS_PHRASE}{_wallet_priority_note}."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {field: {"type": "string"} for field in ENABLED_ID_FIELDS},
    },
}


_TOOL_GET_WALLET_TRANSACTIONS = {
    "name": "clevertap_get_wallet_transactions",
    "description": (
        "Get paginated wallet transaction history (25/page) for a user's wallet, plus unfiltered "
        "promised-points and points-expiring-soon summaries. type accepts comma-separated values "
        "(credit,debit,expired,reverse,refund); all other filters accept only one value each."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "identity": {"type": "string"},
            "wallet_id": {"type": "string"},
            "page": {"type": "integer", "description": "Default 1"},
            "type": {"type": "string", "description": "Comma-separated: credit,debit,expired,reverse,refund"},
            "txn_source": {"type": "string", "enum": ["api", "system", "campaign", "manual", "cashbackcoupon"]},
            "sale_channel": {"type": "string", "description": "Case-sensitive exact match"},
            "campaign_id": {"type": "integer"},
            "order_id": {"type": "string"},
            "location_id": {"type": "string"},
            "from": {"type": "integer", "description": "UTC epoch seconds, inclusive lower bound"},
            "to": {"type": "integer", "description": "UTC epoch seconds, inclusive upper bound; requires from"},
        },
        "required": ["identity", "wallet_id"],
    },
}


_TOOL_FETCH_VOUCHER = {
    "name": "clevertap_fetch_voucher",
    "description": "Fetch partner vouchers assigned to a user (voucher code, list name/tag/expiry, partner, campaign id).",
    "inputSchema": {
        "type": "object",
        "properties": {
            "identity": {"type": "string", "description": "Phone (E.164), email, or CleverTap ID"},
            "page": {"type": "integer", "description": "Default 1"},
        },
        "required": ["identity"],
    },
}


_TOOL_FETCH_COUPON = {
    "name": "clevertap_fetch_coupon",
    "description": (
        "Fetch coupons, optionally filtered by identity or product metadata, and optionally "
        "validated against a specific order (pass order to get isApplicable + savings breakdown; "
        "omit it to skip validation and always get isApplicable=true)."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "identity": {"type": "string"},
            "coupon_code": {"type": "string", "description": "Fetch details for one specific coupon"},
            "metadata_key": {"type": "string", "description": "Comma-separated metadata keys to filter by"},
            "metadata_value": {"type": "string", "description": "Comma-separated values matching metadata_key"},
            "condition": {"type": "string", "enum": ["OR", "AND"], "description": "Combine metadata filters (default OR)"},
            "order": {
                "type": "object", "additionalProperties": True,
                "description": "Order details (orderId, saleAmount, items[], metadata, etc.) for applicability validation",
            },
        },
    },
}


_TOOL_VALIDATE_COUPON = {
    "name": "clevertap_validate_coupon",
    "description": (
        "Validate whether a coupon code is usable for a given order, without redeeming it "
        "(case-insensitive code match). identity is required if the coupon is scoped to campaign "
        "users; order.items[] is required (productId/unitPrice/quantity per item)."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "coupon_code": {"type": "string"},
            "identity": {"type": "string"},
            "order": {
                "type": "object", "additionalProperties": True,
                "description": "Requires orderId, saleAmount, and items[] (each with productId, unitPrice, quantity)",
            },
        },
        "required": ["coupon_code", "order"],
    },
}


_TOOL_REDEEM_OR_REVERT_COUPON = {
    "name": "clevertap_redeem_or_revert_coupon",
    "description": (
        "Redeem a coupon against an order, or revert a previous redemption. action='redeem' "
        "requires order.saleAmount and order.orderStatus; action='revert' requires coupon_id (the "
        "ID generated at redemption time, not the code) and order.orderStatus='reverted'. The "
        "response's identity field is CleverTap's internal ID, not your input value. WRITE TOOL: "
        "by default (confirm=false) this refuses and makes no API call. Set confirm=true to "
        "actually apply it."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["redeem", "revert"]},
            "coupon_code": {"type": "string"},
            "coupon_id": {"type": "integer", "description": "Required when action='revert'"},
            "identity": {"type": "string"},
            "order": {
                "type": "object", "additionalProperties": True,
                "description": "Requires orderId and items[]; saleAmount+orderStatus required for redeem",
            },
            "confirm": {"type": "boolean", "description": "Must be true to actually redeem/revert."},
        },
        "required": ["action", "coupon_code", "identity", "order"],
    },
}


# --- registration ---------------------------------------------------------------

TOOLS = [
    _TOOL_WALLET_DEBIT_CREDIT,
    _TOOL_GET_WALLET_DETAILS,
    _TOOL_GET_WALLET_TRANSACTIONS,
    _TOOL_FETCH_VOUCHER,
    _TOOL_FETCH_COUPON,
    _TOOL_VALIDATE_COUPON,
    _TOOL_REDEEM_OR_REVERT_COUPON,
]

HANDLERS = {
    "clevertap_wallet_debit_credit": _handle_wallet_debit_credit,
    "clevertap_get_wallet_details": _handle_get_wallet_details,
    "clevertap_get_wallet_transactions": _handle_get_wallet_transactions,
    "clevertap_fetch_voucher": _handle_fetch_voucher,
    "clevertap_fetch_coupon": _handle_fetch_coupon,
    "clevertap_validate_coupon": _handle_validate_coupon,
    "clevertap_redeem_or_revert_coupon": _handle_redeem_or_revert_coupon,
}

WRITES = frozenset(
    {
        "clevertap_redeem_or_revert_coupon",
        "clevertap_wallet_debit_credit",
    }
)
