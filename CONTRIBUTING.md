# Contributing

**This repo describes the CleverTap MCP server and nothing about where it is deployed.**

That is the one rule that is easy to break and hard to undo. Comments and docs here should
explain the server's behaviour — say "the gateway in front of this process" rather than naming
the product that implements it, and keep deployment, credential provisioning, access control
and hostnames with the infrastructure configuration. Reviewers: this is the thing to check for.

## Before you commit

```fish
python3 test_server.py
```

Fourteen checks, no framework, no network — it asserts loudly if a code path tries to reach the
real API. Everything below is enforced by it, so a green run means you have not broken the
invariants.

## Adding a tool

Add three things **in the same domain module** (`profiles`, `analytics`, `campaigns`,
`segments`, `loyalty`):

1. the tool definition, with a hand-written `inputSchema`
2. the handler, in `HANDLERS`
3. the name in `WRITES`, if it mutates CleverTap state

That co-location is the point of the layout: a write tool cannot silently skip step 3, because
the tool would then appear in the read-only surface. `app.py` asserts the three agree.

Adding a domain: write the module, add it to `_DOMAINS` in `app.py`.

## Invariants worth knowing

- **`read` and `write` must partition the tools exactly, with no overlap.** A deployment may
  run a read instance and a write instance behind one gateway, where an overlap is a duplicate
  tool name.
- **Out-of-scope tools are refused before the credential check.** Whether a write is reachable
  must never depend on whether credentials happen to be configured.
- **`confirm=true` is not a security boundary.** It is set by the model, so it guards against
  the model being careless, not against prompt injection in data the model reads. The tool mode
  is the boundary.
- **Write tools stay annotated `destructiveHint: true`** — a gateway policy that filters on it
  silently does nothing without the annotation.

## Things not to tidy

- **The comments in `client.py`.** Each one records a live-API surprise: the region prefix, why
  cursors break under `urlencode`, `status:"success"` arriving with a populated `error`. They
  cost real debugging. Re-test against a real account before "simplifying" any of them.
- **The per-tool wording of `confirm` descriptions.** They look duplicated and are not — each
  tells the model what confirming that specific tool does.
- **The zero-dependency stance.** See the README's dependency section for the trade and the
  trigger for revisiting it. Adding a runtime dependency is a decision, not a detail.

## Releasing

Tests run on every pull request. An **image is built only when a version tag is pushed**, so
main can move without producing a release:

```fish
# keep CleverTapMCPServer.version in app.py in step with the tag
git tag v2.0.1 && git push origin v2.0.1
```

CI publishes `ghcr.io/freeletics/clevertap-mcp-server` at both the version tag and
`sha-<short>`, for linux/amd64 and linux/arm64, and prints the digest in the run summary. Pin
the digest where the server is deployed — a tag can be moved, a digest cannot.

The very first release also needs the ghcr package set to public by hand; package visibility is
separate from repository visibility.

## Credentials

Never commit any. They come from the environment; `.gitignore` covers the usual accidents.

The write tools have never run against a live CleverTap project — see the README. Do not
describe them as verified without evidence, and record what you actually tested.
