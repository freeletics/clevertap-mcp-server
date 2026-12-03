"""The MCP-facing server object: tool listing, resource listing, and tool dispatch.

Transport, authentication and auditing are deliberately absent. An earlier version of this
layer carried its own OAuth 2.1 server, a per-user allow-list and an access-log insert; all
three now belong to the gateway in front of the process, which does them better. This class
only knows CleverTap.
"""

from . import analytics, campaigns, loyalty, profiles, segments
from .config import ENV_LABELS, environment
from .errors import MCPError
from .reference import REFERENCE_RESOURCE, REFERENCE_TEXT

# The five domain modules, each exporting TOOLS / HANDLERS / WRITES. That co-location is
# the point of the split: a tool's schema, its handler and whether it writes live in one
# file, so adding a tool cannot silently skip the write classification.
# Adding a domain: write the module, add it here. Nothing else changes.
_DOMAINS = (profiles, analytics, campaigns, segments, loyalty)

ALL_TOOLS = [tool for domain in _DOMAINS for tool in domain.TOOLS]
HANDLERS = {name: fn for domain in _DOMAINS for name, fn in domain.HANDLERS.items()}

# The 16 tools that mutate CleverTap state. Each also enforces its own `confirm=true`
# argument, but `confirm` is set by the MODEL, so it guards against the model being
# careless, NOT against prompt injection in data the model reads (an Instagram comment, a
# CleverTap profile custom field). The tool mode is the boundary that holds: out-of-scope
# tools are dropped from tools() AND refused in call_tool, so there is no `confirm` to flip.
WRITE_TOOLS = frozenset().union(*(domain.WRITES for domain in _DOMAINS))


def _tag_env(tool, env_label):
    """Stamp the environment onto a tool's description, and annotate read vs write.

    Every tool gets an explicit hint — never leave a read tool with no annotations at all.
    The MCP spec defaults an absent readOnlyHint to false and an absent destructiveHint to
    true, so an unannotated tool reads to a client as "not read-only, potentially
    destructive" by default. Confirmed live: with only the 16 writes annotated, a client
    bucketed all 34 tools — including the 18 reads — under "Write/delete tools" needing
    approval, because the 18 reads carried no annotations to override that default.

    destructiveHint is also what lets a gateway policy recognise a write — such a policy is
    a silent no-op without the annotation.
    """
    tagged = dict(tool)
    tagged["description"] = f"{tool['description']} ENVIRONMENT: {env_label}."
    is_write = tool["name"] in WRITE_TOOLS
    tagged["annotations"] = {
        **tool.get("annotations", {}),
        "readOnlyHint": not is_write,
        "destructiveHint": is_write,
    }
    return tagged


# Which slice of the 37 tools a process exposes. The read and write sets are disjoint, so a
# `read` instance and a `write` instance can sit behind one gateway without tool-name
# collisions, letting the gateway grant the write half to fewer people. A reader sees 21 tools
# at that URL; someone granted both sees all 37.
TOOL_MODES = ("all", "read", "write")

_ALL_NAMES = frozenset(tool["name"] for tool in ALL_TOOLS)
_MODE_TOOLS = {
    "all": _ALL_NAMES,
    "read": _ALL_NAMES - WRITE_TOOLS,
    "write": WRITE_TOOLS,
}


class CleverTapMCPServer:
    """One CleverTap project, exposed as MCP tools.

    `env_key` selects the label only — every tool and code path is identical for both
    deployments; the credentials in the environment decide which project is reached. Run one
    process per project.

    `mode` selects which tools this process exposes: "all", "read" (the 21 reads) or "write"
    (the 16 writes). A tool outside the mode is absent from tools() AND refused by
    call_tool(), before any credential check — so the boundary does not depend on
    configuration having landed.
    """

    version = "2.3.0"

    def __init__(self, mcp_name, env_key, mode="all"):
        if env_key not in ENV_LABELS:
            raise ValueError(f"unknown env_key {env_key!r}; expected one of {sorted(ENV_LABELS)}")
        if mode not in TOOL_MODES:
            raise ValueError(f"unknown mode {mode!r}; expected one of {list(TOOL_MODES)}")
        self.name = mcp_name
        self.env = environment(env_key)
        self.mode = mode
        self.exposed = _MODE_TOOLS[mode]

    def tools(self):
        return [
            _tag_env(t, self.env["label"]) for t in ALL_TOOLS if t["name"] in self.exposed
        ]

    def instructions(self):
        """Server-level guidance, returned once in the initialize result.

        Says what this instance is and is not, so the model does not attempt a tool that was
        never offered. Deliberately here rather than appended to all 37 tool descriptions:
        tools/list is ~3.6k tokens and stays resident for the whole conversation, so a
        per-tool sentence costs ~265 tokens every session to convey what one sentence conveys
        for ~14. The environment label stays per-tool because both projects expose identically
        named tools, so a caller with both connectors open needs it at the point of use.
        """
        scope = {
            "all": "Both read and write tools are available.",
            "read": "READ-ONLY: the write tools are not available and calls to them are refused.",
            "write": "WRITE-ONLY: the read tools are not available. Pair with the read-only "
                     "instance for lookups — sending a campaign requires reading it first.",
        }[self.mode]
        return (
            f"CleverTap MCP server for {self.env['label']}. {scope} "
            "Write tools additionally require confirm=true; without it the upload tools run "
            "CleverTap's own dryRun validation and the rest refuse and send nothing."
        )

    def resources(self):
        return [REFERENCE_RESOURCE]

    def read_resource(self, uri):
        if uri == REFERENCE_RESOURCE["uri"]:
            return REFERENCE_TEXT
        return None

    def call_tool(self, name, args):
        env = self.env

        # Belt to tools()' braces, and checked before credentials so a refusal never
        # depends on configuration: a client holding a stale tool list, or one guessing
        # names, cannot reach a tool outside this process's mode.
        if name not in self.exposed:
            if name in HANDLERS:
                raise MCPError(
                    -32601,
                    f"{name} is not exposed by this server (CLEVERTAP_TOOLS={self.mode}). "
                    "Nothing was sent to CleverTap.",
                )
            raise MCPError(-32601, f"Unknown tool: {name}")

        if not env["account_id"] or not env["passcode"]:
            return (
                f"{env['label']} has no credentials configured yet — set "
                "CLEVERTAP_ACCOUNT_ID and CLEVERTAP_PASSCODE in the environment. "
                "Nothing was sent to CleverTap.",
                True,
            )

        return HANDLERS[name](env, args)
