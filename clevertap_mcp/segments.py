"""Remote config, custom-list segments, and catalog uploads."""

import json

from .errors import MCPError
from .client import ct_request, is_error, s3_put


def _handle_get_category_groups(env, args):
    resp = ct_request(env, "GET", "/category-groups")
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_create_remote_config_variables(env, args):
    variable_definitions = args.get("variable_definitions")
    if not isinstance(variable_definitions, dict) or not variable_definitions:
        raise MCPError(-32602, "variable_definitions (object) is required")

    confirm = bool(args.get("confirm", False))
    if not confirm:
        return (
            f"Refused: confirm=false. This would write {len(variable_definitions)} variable(s) to "
            "the Remote Config draft in this environment (still requires a manual publish from the "
            "dashboard to take effect). Set confirm=true to actually write the draft.",
            False,
        )
    resp = ct_request(env, "POST", "/1/createVars", body={"variableDefinitions": variable_definitions})
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_delete_remote_config_variables(env, args):
    delete_all = bool(args.get("delete_all_vars", False))
    variable_names = args.get("variable_names")
    if not delete_all and not (isinstance(variable_names, list) and variable_names):
        raise MCPError(-32602, "Provide variable_names (array), or delete_all_vars=true")

    confirm = bool(args.get("confirm", False))
    if not confirm:
        target = "ALL variables" if delete_all else f"{len(variable_names)} variable(s)"
        return (
            f"Refused: confirm=false. This would delete {target} from the Remote Config draft in "
            "this environment. Set confirm=true to actually delete.",
            False,
        )
    body = {"deleteAllVars": True} if delete_all else {"variableNames": variable_names}
    resp = ct_request(env, "POST", "/1/deleteVars", body=body)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_get_remote_config_variables(env, args):
    identity, clevertap_id = args.get("identity"), args.get("clevertap_id")
    if not identity and not clevertap_id:
        raise MCPError(-32602, "Provide identity or clevertap_id")
    body = {"includeDefaults": bool(args.get("include_defaults", False))}
    if clevertap_id:
        body["clevertapId"] = clevertap_id
    if identity:
        body["identity"] = identity
    resp = ct_request(env, "POST", "/1/getVars", body=body)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_create_custom_list_segment(env, args):
    name, creator, email, csv_content = (
        args.get("name"), args.get("creator"), args.get("email"), args.get("csv_content")
    )
    if not (name and creator and email and csv_content):
        raise MCPError(-32602, "name, creator, email (must be an admin email), and csv_content are required")

    confirm = bool(args.get("confirm", False))
    if not confirm:
        return (
            f"Refused: confirm=false. This would create/replace the '{name}' custom-list segment "
            "in this environment from the provided CSV. Set confirm=true to actually upload.",
            False,
        )

    url_resp = ct_request(env, "POST", "/get_custom_list_segment_url")
    presigned = url_resp.get("presignedS3URL")
    if not presigned:
        return json.dumps(url_resp, indent=2), True
    ok, err = s3_put(presigned, csv_content.encode("utf-8"))
    if not ok:
        return err, True

    complete_body = {
        "name": name, "creator": creator, "email": email,
        "filename": args.get("filename", f"{name}.csv"), "url": presigned,
    }
    if "replace" in args:
        complete_body["replace"] = bool(args["replace"])
    resp = ct_request(env, "POST", "/upload_custom_list_segment_completed", body=complete_body)
    return json.dumps(resp, indent=2), is_error(resp)


def _handle_upload_catalog(env, args):
    name, creator, email, csv_content = (
        args.get("name"), args.get("creator"), args.get("email"), args.get("csv_content")
    )
    if not (name and creator and email and csv_content):
        raise MCPError(-32602, "name, creator, email (must be an admin email), and csv_content are required")

    confirm = bool(args.get("confirm", False))
    if not confirm:
        return (
            f"Refused: confirm=false. This would create/replace the '{name}' catalog in this "
            "environment from the provided CSV (max 20 columns, 5,000,000 rows, 5 catalogs per "
            "account, Name/ImageURL/Category mandatory columns). Set confirm=true to actually upload.",
            False,
        )

    url_resp = ct_request(env, "POST", "/get_catalog_url")
    presigned = url_resp.get("presignedS3URL")
    if not presigned:
        return json.dumps(url_resp, indent=2), True
    ok, err = s3_put(presigned, csv_content.encode("utf-8"))
    if not ok:
        return err, True

    complete_body = {"name": name, "creator": creator, "email": email, "url": presigned}
    if "replace" in args:
        complete_body["replace"] = bool(args["replace"])
    if "override" in args:
        complete_body["override"] = bool(args["override"])
    if args.get("is_location_catalog"):
        complete_body["isLocationCatalog"] = True
    resp = ct_request(env, "POST", "/upload_catalog_completed", body=complete_body)
    return json.dumps(resp, indent=2), is_error(resp)


_TOOL_GET_CATEGORY_GROUPS = {
    "name": "clevertap_get_category_groups",
    "description": "List the subscription/category groups configured on the dashboard (name, key, description, channels, timestamps). No parameters.",
    "inputSchema": {"type": "object", "properties": {}},
}


_TOOL_CREATE_REMOTE_CONFIG_VARIABLES = {
    "name": "clevertap_create_remote_config_variables",
    "description": (
        "Define Remote Config variables in the account's draft (name -> {type, defaultValue, "
        "description}; type is one of string/boolean/number, inferred from defaultValue if "
        "omitted; dot-notation names like 'ui.colors.primary' create folders). Must still be "
        "published from the dashboard to take effect; fails if another user already has an "
        "unpublished draft. WRITE TOOL: by default (confirm=false) this refuses and makes no API "
        "call. Set confirm=true to actually write the draft."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "variable_definitions": {
                "type": "object", "additionalProperties": True,
                "description": 'e.g. {"welcome_message": {"type": "string", "defaultValue": "Hello!"}, "max_retries": {"defaultValue": 3}}',
            },
            "confirm": {"type": "boolean", "description": "Must be true to actually write the draft."},
        },
        "required": ["variable_definitions"],
    },
}


_TOOL_DELETE_REMOTE_CONFIG_VARIABLES = {
    "name": "clevertap_delete_remote_config_variables",
    "description": (
        "Delete Remote Config variables (by name, dot-notation supported) or all of them, from "
        "the account's draft — still requires a dashboard publish to take effect. If every name "
        "in variable_names is already nonexistent, CleverTap returns HTTP 400 rather than a "
        "partial success. WRITE TOOL: by default (confirm=false) this refuses and makes no API "
        "call. Set confirm=true to actually delete."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "variable_names": {"type": "array", "items": {"type": "string"}, "description": "Names to delete (ignored if delete_all_vars=true)"},
            "delete_all_vars": {"type": "boolean", "description": "Delete every variable — takes precedence over variable_names"},
            "confirm": {"type": "boolean", "description": "Must be true to actually delete."},
        },
    },
}


_TOOL_GET_REMOTE_CONFIG_VARIABLES = {
    "name": "clevertap_get_remote_config_variables",
    "description": (
        "Get resolved Remote Config variable values for a user by identity or clevertap_id (if "
        "both given, clevertap_id takes precedence for lookup). Falls back to default values "
        "with status=success if the user doesn't exist — no new profile is created. A hard error "
        "uses status='error' (not 'fail') with no variables key."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "identity": {"type": "string"},
            "clevertap_id": {"type": "string", "description": "CleverTap Global Object ID"},
            "include_defaults": {"type": "boolean", "description": "Include variables with only default (no user-specific) values (default false)"},
        },
    },
}


_TOOL_CREATE_CUSTOM_LIST_SEGMENT = {
    "name": "clevertap_create_custom_list_segment",
    "description": (
        "Create (or, with replace=true, update) a dashboard audience segment from a CSV list of "
        "users — this DOES create a real segment, contrary to the general assumption that "
        "CleverTap has no segment-creation API. Runs all 3 steps atomically (get a pre-signed S3 "
        "URL, upload the CSV, signal completion). email must be an admin's email on this account. "
        "The exact CSV column spec is not in local docs — confirm the expected columns with "
        "CleverTap/the dashboard before relying on this. WRITE TOOL: by default (confirm=false) "
        "this refuses and makes no API/S3 calls. Set confirm=true to actually upload."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Segment name"},
            "creator": {"type": "string", "description": "Name of the user making this call"},
            "email": {"type": "string", "description": "Must be an admin email on this account"},
            "csv_content": {"type": "string", "description": "Raw CSV file content"},
            "filename": {"type": "string", "description": "Filename to record (default '<name>.csv')"},
            "replace": {"type": "boolean", "description": "Replace users in an existing segment of the same name"},
            "confirm": {"type": "boolean", "description": "Must be true to actually upload."},
        },
        "required": ["name", "creator", "email", "csv_content"],
    },
}


_TOOL_UPLOAD_CATALOG = {
    "name": "clevertap_upload_catalog",
    "description": (
        "Create (or, with replace=true, replace) a product/location catalog from a CSV file, "
        "used for personalized recommendations in campaigns. This is a whole-file bulk "
        "replace — there is no per-item create/update/delete/get endpoint. Runs all 3 steps "
        "atomically (get a pre-signed S3 URL, upload the CSV, signal completion). Mandatory CSV "
        "columns: Name, ImageURL, Category. Max 20 columns, 5,000,000 rows, 5 catalogs per "
        "account (use override=true with replace=true to force-update even if columns are "
        "missing). Actual processing result is emailed to `email`, which must be an admin email. "
        "WRITE TOOL: by default (confirm=false) this refuses and makes no API/S3 calls. Set "
        "confirm=true to actually upload."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Catalog name"},
            "creator": {"type": "string", "description": "Name of the user making this call"},
            "email": {"type": "string", "description": "Must be an admin email on this account"},
            "csv_content": {"type": "string", "description": "Raw CSV file content"},
            "replace": {"type": "boolean", "description": "Replace an existing catalog with the same name"},
            "override": {"type": "boolean", "description": "Requires replace=true; forces the update even if columns are missing"},
            "is_location_catalog": {"type": "boolean", "description": "Flag this as a location catalog (e.g. store IDs) instead of a product catalog"},
            "confirm": {"type": "boolean", "description": "Must be true to actually upload."},
        },
        "required": ["name", "creator", "email", "csv_content"],
    },
}


# --- registration ---------------------------------------------------------------

TOOLS = [
    _TOOL_GET_CATEGORY_GROUPS,
    _TOOL_CREATE_REMOTE_CONFIG_VARIABLES,
    _TOOL_DELETE_REMOTE_CONFIG_VARIABLES,
    _TOOL_GET_REMOTE_CONFIG_VARIABLES,
    _TOOL_CREATE_CUSTOM_LIST_SEGMENT,
    _TOOL_UPLOAD_CATALOG,
]

HANDLERS = {
    "clevertap_get_category_groups": _handle_get_category_groups,
    "clevertap_create_remote_config_variables": _handle_create_remote_config_variables,
    "clevertap_delete_remote_config_variables": _handle_delete_remote_config_variables,
    "clevertap_get_remote_config_variables": _handle_get_remote_config_variables,
    "clevertap_create_custom_list_segment": _handle_create_custom_list_segment,
    "clevertap_upload_catalog": _handle_upload_catalog,
}

WRITES = frozenset(
    {
        "clevertap_create_custom_list_segment",
        "clevertap_create_remote_config_variables",
        "clevertap_delete_remote_config_variables",
        "clevertap_upload_catalog",
    }
)
