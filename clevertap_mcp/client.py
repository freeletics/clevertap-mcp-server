"""Low-level authenticated HTTP against one CleverTap environment.

Every quirk documented in these functions was confirmed against the live API — read the
comments before "simplifying" any of it.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import (
    API_BASE,
    HTTP_TIMEOUT,
    PATH_TO_POLL_ENDPOINT,
    POLL_INTERVAL,
    POLL_TIMEOUT,
)


def ct_request(env, method, path, body=None, params=None, extra_headers=None, timeout=HTTP_TIMEOUT):
    """Low-level authenticated request against one CleverTap environment.

    Always returns a dict — HTTP and network errors are normalized into
    {"status": "fail", "error": ..., "code": ...} rather than raised, so every
    caller can branch on resp.get("status") the same way regardless of failure mode.
    """
    url = API_BASE + path
    if params:
        # CleverTap's own docs show cursor/req_id values already containing literal
        # percent-encoded sequences (e.g. "%2F", "%3D") inside the JSON response —
        # they're pre-encoded for direct reuse in a URL. urlencode() would re-escape
        # that literal "%" to "%25" and corrupt the cursor (confirmed live: caused
        # CleverTap to reject the token with "Incorrect Usage"). quote(safe="%")
        # leaves any existing "%XX" sequences alone while still encoding genuinely
        # unsafe raw characters (e.g. "+"/"@" in an email lookup param).
        query = "&".join(
            f"{urllib.parse.quote(str(k), safe='')}={urllib.parse.quote(str(v), safe='%')}"
            for k, v in params.items()
        )
        url += "?" + query

    headers = {
        "X-CleverTap-Account-Id": env["account_id"],
        "X-CleverTap-Passcode": env["passcode"],
    }
    if extra_headers:
        headers.update(extra_headers)
    data = None
    if method == "POST":
        headers["Content-Type"] = "application/json"
        data = json.dumps(body if body is not None else {}).encode("utf-8")

    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {"status": "success"}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                parsed.setdefault("status", "fail")
                parsed.setdefault("code", e.code)
                return parsed
        except Exception:
            pass
        return {"status": "fail", "error": raw or str(e), "code": e.code}
    except Exception as e:
        return {"status": "fail", "error": str(e)}


def s3_put(url, data_bytes, content_type="text/csv"):
    """Raw PUT straight to a CleverTap-issued pre-signed S3 URL — no CleverTap auth
    headers involved, per the Catalog/Custom List upload docs."""
    req = urllib.request.Request(url, data=data_bytes, method="PUT", headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT):
            return True, None
    except urllib.error.HTTPError as e:
        return False, f"S3 upload failed: HTTP {e.code} {e.read().decode('utf-8', errors='replace')}"
    except Exception as e:
        return False, f"S3 upload failed: {e}"


def is_error(resp):
    # Some CleverTap endpoints (confirmed live on Get Campaign Report) return
    # status="success" alongside a populated "error" key for logical failures
    # (e.g. "This target hasn't been completed") rather than status="fail" as
    # their own docs claim — check both rather than trusting status alone.
    return resp.get("status") == "fail" or bool(resp.get("error"))


def ct_request_with_poll(env, path, body):
    """POST to a pollable counts/trends endpoint and poll briefly for a synchronous result.

    CleverTap recommends waiting 30s between polls, which is too long to block a single
    MCP tool call on. Poll a few times inline instead (POLL_INTERVAL/POLL_TIMEOUT); if it's
    still "partial" when the budget runs out, hand the req_id back so the model can retrieve
    it later via clevertap_poll_result instead of the call hanging indefinitely.
    """
    resp = ct_request(env, "POST", path, body=body)
    deadline = time.time() + POLL_TIMEOUT
    while resp.get("status") == "partial" and "req_id" in resp and time.time() < deadline:
        time.sleep(POLL_INTERVAL)
        resp = ct_request(env, "GET", path, params={"req_id": resp["req_id"]})
    return resp


def format_pollable_response(resp, path):
    if resp.get("status") == "partial" and "req_id" in resp:
        endpoint_key = PATH_TO_POLL_ENDPOINT[path]
        msg = (
            f"Still processing after inline polling (status=partial). Call clevertap_poll_result "
            f"with endpoint='{endpoint_key}' and req_id={resp['req_id']!r} in a little while to "
            "retrieve the result."
        )
        return msg, False
    return json.dumps(resp, indent=2), is_error(resp)
