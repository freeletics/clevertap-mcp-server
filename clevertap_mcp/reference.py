"""The clevertap://reference resource — a compact API cheat-sheet for the model."""

from .config import API_BASE, POLL_TIMEOUT, REGION


REFERENCE_RESOURCE = {
    "uri": "clevertap://reference",
    "name": "CleverTap API Reference",
    "description": "Compact reference: auth, status semantics, polling, upload dry-runs, and Create Campaign payload shapes.",
    "mimeType": "text/plain",
}


REFERENCE_TEXT = f"""\
CLEVERTAP API REFERENCE — region {REGION}, base URL {API_BASE}
================================================================

AUTH
  Headers: X-CleverTap-Account-Id, X-CleverTap-Passcode, and (POST only) Content-Type: application/json.
  Region is fixed to {REGION} for both the Integration and Production instances of this server.

RESPONSE STATUS SEMANTICS
  status: "success" — request completed; look at endpoint-specific fields.
  status: "fail"     — check the "error" (and "code") fields.
  status: "partial"  — still processing; response includes a req_id to poll.
    Applies to: get_event_count, get_profile_count, top_property_counts, trends.
    These tools poll inline for ~{POLL_TIMEOUT}s; if still partial, use clevertap_poll_result
    with the endpoint name and req_id from the response.

CURSORS (get_user_profiles / get_events bulk mode)
  Step 1 (event_name+from+to) returns a cursor; pass it back as `cursor` to continue paging.
  Profile cursors expire after 4 days; event cursors expire after 4h (or 1h idle).
  A response with no next_cursor means no more pages.

WRITE TOOLS AND THE confirm GATE
  upload_user_profiles, upload_events, create_campaign, and stop_campaign all require
  confirm=true to actually write. Without it:
    - upload_user_profiles / upload_events run with CleverTap's dryRun=1 — validates the
      payload (including per-record errors in "unprocessed") without persisting anything.
    - create_campaign forces estimate_only=true — returns an audience-size estimate, creates
      nothing.
    - stop_campaign makes no API call at all and just describes what it would do.
  This gate is identical on both the Integration and Production instances of this server —
  the separate credentials, not extra code, are what isolate them.

CREATE CAMPAIGN — target_mode values
  push, webpush, email, sms, whatsapp, webhook, notificationinbox (app inbox).
  No other target_mode exists via this API — there is no journeys, native-display, or
  in-app-message creation endpoint.
  draft:true and Liquid personalization are only confirmed by CleverTap's docs for
  target_mode="push". Email support for draft/Liquid is UNVERIFIED — test empirically
  (e.g. with confirm=false / estimate_only first) before relying on it.

  Minimal shape (varies by target_mode — see CleverTap's Create Campaign docs for full field
  list per channel):
    {{
      "name": "My Campaign",
      "target_mode": "push",
      "where": {{"event_name": "App Launched", "from": 20260101, "to": 20260303}},
      "content": {{"title": "Hi!", "body": "..."}},
      "when": "now"
    }}
  Pass "where": {{}} to target the entire user base instead of an event-based segment.
  "when" can be "now", or an object: {{"type": "later", "delivery_date_time": ["20260510 15:20"]}},
  or a recurring schedule: {{"type": "recurring", "repeat_type": "week", "repeat_on_days_of_week": [...], ...}}.

SEND MESSAGE API (clevertap_send_message) vs CREATE CAMPAIGN
  Distinct endpoint family, one URL per channel (/1/send/{{sms,push,webpush,email,whatsapp}}.json).
  Targets an explicit `to` object (FBID/Email/Identity/objectId arrays, max 1000 recipients total)
  instead of an event/property segment — there is no `where` clause. Use tag_group or campaign_id
  (not both) to attribute delivery stats. No native dry-run; confirm=false refuses locally.

EXTERNAL TRIGGER API (clevertap_trigger_external_campaign) — Public Beta
  Fires pre-built "External Trigger" campaigns for specific users with personalization data.
  1 campaign_id -> /1/send/externaltrigger.json (single or multiple users).
  2-5 campaign_ids -> /2/send/externaltrigger.json (requires the separate X-CleverTap-Token
  header/credential — CleverTap's own docs never state where to obtain this value; best guess,
  UNCONFIRMED, is the dashboard's Settings > Projects "Project Token". Set it as CLEVERTAP_TOKEN
  in the environment if/when you have a confirmed value — until then, multi-campaign triggers
  return a clear "not configured" error and single-campaign triggers work fine without it.

DELETE / DEMERGE USER PROFILE
  clevertap_delete_user_profile: exactly one of identity or guid (string or array, max 100).
  Processed ~24h later; irreversible.
  clevertap_demerge_user_profile: identities array only (custom identities, no guid/objectId,
  max 100). Processed within ~5 min during the account's 4-7AM local window.
  Both are WRITE TOOLs with no native dry-run — confirm=false refuses locally.

UPLOAD DEVICE TOKENS (clevertap_upload_device_tokens)
  Same /1/upload endpoint as upload_events/upload_user_profiles, type="token" instead of
  "event"/"profile". objectId is the ONLY accepted identifier (no identity/FBID/GPID). Same
  dryRun=1-when-unconfirmed behavior as the other two upload tools.

BULLETINS (clevertap_trigger_bulletin)
  Raises a business_event that fires a pre-configured dashboard Bulletin. Property values must
  be strings (CleverTap only supports String type here), event keys <=120 chars, values <=512
  bytes. No native dry-run; confirm=false refuses locally.

SETTINGS (clevertap_get_category_groups)
  Read-only, no params. Lists subscription/category groups (Newsletter, Product Updates, etc.)
  and which channels each applies to.

REMOTE CONFIG VARIABLES
  create/delete operate on a single shared draft per account — fails with "Draft of another user
  already exists" if someone else has an unpublished draft; changes need a manual dashboard
  publish to take effect. get_remote_config_variables falls back to default values (status=
  success) for a nonexistent identity/clevertap_id rather than erroring; a genuine hard error
  uses status="error" (not "fail") with no "variables" key — this server's error detection
  already accounts for that (checks for a populated "error" key regardless of status string).

CUSTOM LIST SEGMENTS (clevertap_create_custom_list_segment)
  This DOES create a real dashboard audience segment from an uploaded CSV of user identifiers —
  contrary to the general assumption that CleverTap has no segment-creation API, it does, just
  via list upload rather than event/property rules. email must be an admin's email. The exact
  CSV column spec isn't in local docs; confirm with CleverTap/the dashboard before relying on a
  specific column layout. No native dry-run; confirm=false refuses locally (no S3/API calls made).

CATALOG (clevertap_upload_catalog)
  Whole-file bulk replace only — there is no per-item catalog CRUD via this API. Mandatory CSV
  columns: Name, ImageURL, Category. Max 20 columns, 5,000,000 rows, 5 catalogs per account.
  Processing result is emailed to the admin `email` you provide, not returned synchronously.
  No native dry-run; confirm=false refuses locally (no S3/API calls made).

WALLET / VOUCHER / COUPON (adjacent "promo" API family, /1/promo/*)
  clevertap_wallet_debit_credit: points always positive; transaction_type picks direction.
  bucket_type=PENDING only valid for CREDIT. No native dry-run; confirm=false refuses locally.
  clevertap_get_wallet_details / clevertap_get_wallet_transactions / clevertap_fetch_voucher:
  read-only.
  clevertap_fetch_coupon / clevertap_validate_coupon: read-only (validate checks applicability
  without redeeming).
  clevertap_redeem_or_revert_coupon: WRITE TOOL, action=redeem or revert; revert requires
  coupon_id (the ID returned when the coupon was redeemed, not the code itself). The response's
  "identity" field is CleverTap's internal ID, not your input value — don't compare them.
  No native dry-run; confirm=false refuses locally.

NOT AVAILABLE VIA THE CLEVERTAP API (confirmed via full docs review — don't build tools for these)
  Event/property-rule segment builder (list-based segments ARE supported — see Custom List
  above), Journeys (creation, listing, or analytics), MAU/usage/quota monitoring, automation
  health alerts, discount-optimization analytics, content localization, and in-app messages /
  native display campaigns (Create Campaign only supports the target_mode values listed above).
  Also out of scope for this server (different auth entirely — Bearer tokens, not Account-Id/
  Passcode): SCIM dashboard-user management, and the Tokenize/Detokenize PCI vault API.

UPLOAD LIMITS
  Max 1000 records per call for upload_user_profiles, upload_events, and upload_device_tokens.
  Each profile/event record needs one of identity / FBID / GPID / objectId; token records need
  objectId only. Send Message and External Trigger cap at 1000 total recipients per call.
"""
