"""Region, timeouts, credentials, and the CleverTap path maps."""

import os


# --- Configuration -----------------------------------------------------------
# One codebase, two deployments — "integration" talks to a CleverTap test project,
# "production" talks to the live one. The only
# difference between them is which credentials they read; every tool, schema, and code
# path below is identical. Which one this process serves is chosen by CLEVERTAP_ENV
# (see server.py): run one container per environment, same image, different env.

REGION = "eu1"  # CleverTap's own docs are inconsistent about whether EU needs this
# prefix — confirmed via a live test call that it does. Do not "simplify" to
# api.clevertap.com without re-testing against a real account.
API_BASE = f"https://{REGION}.api.clevertap.com"

HTTP_TIMEOUT = 60  # CleverTap recommends a 60s timeout on all API calls
POLL_INTERVAL = 3  # seconds between inline status polls for {"status":"partial"} responses
POLL_TIMEOUT = 18  # seconds to poll inline before handing req_id back to the model


ENV_LABELS = {
    "integration": "CleverTap INTEGRATION (test data)",
    "production": "CleverTap PRODUCTION (live data)",
}


def environment(env_key):
    """Build the `env` dict that every handler receives.

    One process serves exactly one CleverTap project, so all three credentials come from
    the same env vars regardless of env_key — the deployment (which credentials feed the
    container) is what separates integration from production, not the code. env_key only
    selects the human-readable label, which is appended to every tool description so the
    model can see which project it is talking to.

    `or None` because every credential is optional at import time: a missing (or empty — a
    secret store can hold a blank value) one degrades to the "not configured yet" tool error
    in call_tool() rather than crashing, so the server still starts and reports healthy while
    credentials are being wired up.
    """
    return {
        "label": ENV_LABELS[env_key],
        "account_id": os.environ.get("CLEVERTAP_ACCOUNT_ID") or None,
        "passcode": os.environ.get("CLEVERTAP_PASSCODE") or None,
        # X-CleverTap-Token — a separate credential CleverTap requires only for the
        # multi-campaign External Trigger endpoint (/2/send/externaltrigger.json).
        # Optional: single-campaign triggers work without it.
        "token": os.environ.get("CLEVERTAP_TOKEN") or None,
    }


# Endpoints that can respond {"status": "partial", "req_id": ...} while CleverTap
# finishes processing asynchronously. Keyed by the name exposed on the
# clevertap_poll_result tool, since a bare req_id doesn't say which path to poll.
POLLABLE_PATHS = {
    "event_count": "/1/counts/events.json",
    "profile_count": "/1/counts/profiles.json",
    "top_property_counts": "/1/counts/top.json",
    "trends": "/1/counts/trends.json",
}
PATH_TO_POLL_ENDPOINT = {path: key for key, path in POLLABLE_PATHS.items()}


# Send Message API — targets explicit identity lists rather than event segments,
# one base URL per channel. Distinct endpoint family from Create Campaign.
SEND_MESSAGE_PATHS = {
    "sms": "/1/send/sms.json",
    "push": "/1/send/push.json",
    "webpush": "/1/send/webpush.json",
    "email": "/1/send/email.json",
    "whatsapp": "/1/send/whatsapp.json",
}


# Which CleverTap identifier types actually resolve a profile depends on the account's
# Settings > User Identity config ("How do you want to identify logged-in users?" — Email ID /
# Mobile number / Identity, independently toggleable) — not on which parameters the API or this
# tool's schema accepts. Confirmed live against a real account: identical calls to
# get_user_profiles with identity vs. email — identity succeeded, email returned
# {"status": "fail", "code": 503} with no further detail, because Email ID was unchecked for
# that account. Rather than advertise a parameter and then explain why not to use it (which
# costs tokens on every tools/list to describe a footgun), the disabled ones are removed from
# the schema entirely. Default keeps all three, since a different CleverTap account might have
# more than one enabled; set this to match the account actually behind this deployment.
_ID_ORDER = ("identity", "email", "objectId")
IDENTIFIER_TYPES = frozenset(
    f.strip() for f in (os.environ.get("CLEVERTAP_IDENTIFIER_TYPES") or ",".join(_ID_ORDER)).split(",")
    if f.strip()
)
# Never empty — a typo'd or unrecognised env var value falls back to showing everything, same
# as before this existed, rather than silently hiding every lookup option.
ENABLED_ID_FIELDS = tuple(f for f in _ID_ORDER if f in IDENTIFIER_TYPES) or _ID_ORDER


def _join_or(items):
    """'identity' / 'identity or email' / 'identity, email, or objectId'."""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} or {items[1]}"
    return f"{', '.join(items[:-1])}, or {items[-1]}"


ID_FIELDS_PHRASE = _join_or(ENABLED_ID_FIELDS)
