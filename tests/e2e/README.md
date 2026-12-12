# Hosted marketplace acceptance

This separate runner tests an exact uploaded ZIP, the optional installed CLI
and all thirteen declared hosted tools. It never uploads source automatically.
Live runs require the dedicated reviewer account's existing synthetic snapshot:
pricing.py, checkout.py and test_pricing.py as specified in scenarios.json.
It verifies those source contents before invoking build_graph once. A missing
or different snapshot is a failed prerequisite, never a skipped success.

Python 3.11+ and the pinned dependencies are required. Default execution makes
no external requests; its HTTP tests use loopback and its processes are owned
short-lived fixtures. It reports offline scope explicitly.

```sh
uv run --no-project --with-requirements tests/e2e/requirements.txt python -m unittest discover -s tests/e2e -v
uv run --no-project --with-requirements tests/e2e/requirements.txt python tests/e2e/marketplace.py --package /path/to/uploaded.zip --receipt /path/to/new-offline-receipt.json
```

Run one project's live acceptance at a time after the gateway/test owner
releases the shared slot. The installed Wingbox executable and Git must be
available. Supply a private (mode 0600) JSON token file containing an array
with one `{service: "wingbox", access_token: "..."}` entry. Never put tokens
in shell arguments or repository files.

```sh
uv run --no-project --with-requirements tests/e2e/requirements.txt python tests/e2e/marketplace.py --live --package /path/to/uploaded.zip --cli /path/to/wingbox --token-file /private/path/to/tokens.json --agent-report /path/to/separate-agent-report.md --receipt /path/to/new-live-receipt.json
```

The receipt binds ZIP SHA-256, skills, exact live tool inventory, executed
cases and explicit limits. Missing tool/skill mappings fail. Each call is
sequential with 150 ms pacing, no automatic retries, a 35-second HTTP bound
(60 for build_graph), an 8 MiB response limit and a 300-second total deadline.
SSE heartbeats cannot extend it. Local subprocess output is capped at 1 MiB;
cleanup kills the owned POSIX process group, drains the remaining pipe under
a separate five-second bound and waits for completion. Previous receipts
cannot be overwritten. Test output and credentials stay outside the repository.

The CLI flow builds a new three-file graph, checks impact/source, then creates
a temporary Git commit and verifies an actual changed function. Hosted checks
cover all thirteen tools, schema validation, exact synthetic facts, dependency
and call paths, layers, boundaries, graph queries, invalid paths/arguments,
unavailable Git history and recovery after errors. Modern server/discover is
tested with 2026-07-28 metadata; a genuinely unsupported-version/method response
is recorded explicitly and uses the supported handshake version. Other
discovery errors fail, and unsupported is never reported as modern support.

The three-file fixture correctly reports architecture boundaries as not checked
and call tracing as module-level fallback. Those are verified capabilities and
limits, not architecture compliance or exact function-call edges. Rejecting an
account argument is not proof of two-tenant isolation. Local cancellation tests
do not prove remote worker teardown; the gateway's separate E2E covers that.
The protocol/CLI runner is not an LLM or native ChatGPT installation test.
The optional agent report is hashed separately and its claims remain separate.

## Observed tool naming

The captured hosted tools/list contains thirteen verb_noun names and no case
where one complete tool name prefixes another. The count meets the 3-15 range.
The full local MCP has fourteen tools; hosted deliberately omits list_changes
because uploaded ZIPs lack Git history. This local assessment of the recorded
API is not a fresh Glama score. No tool or parameter was renamed.

## Test adapter provenance

core.py and the bounded-I/O cases in test_marketplace.py are adapted from
[dwg-mcp f455171](https://github.com/aileron-tech/dwg-mcp/tree/f4551719d4295bd5f177ae149b5ef475733a55a6/tests/e2e),
under MPL-2.0; LICENSE-MPL-2.0 preserves that license. They are test adapters,
not Wingbox product code or a shipped dependency. Wingbox's overall license
and the local/Claude/marketplace bundles remain unchanged.
