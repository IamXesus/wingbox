# Wingbox: local CLI and hosted MCP

Inspect the code graph of an uploaded source snapshot: what a change touches,
where definitions live, who uses them, and how modules depend on each other.
This OpenAI package is named `wingbox-hosted`, displayed as **Wingbox**, and
connects to https://wingbox.aileron-tech.com/mcp. The package bundles setup, CLI and hosted skills. An explicit local checkout
with a terminal selects the CLI; an explicit uploaded snapshot selects hosted
MCP. Missing source context prompts one choice. Local source is never uploaded
automatically. The CLI executable is installed separately.

## Connect and upload

Connect your Aileron account through the client OAuth flow. This package uses
a registered public PKCE client and requests `wingbox:mcp` plus `offline_access`
for renewable sessions. It contains no secret or token. The existing API-key
connection remains available in clients that support it; the separate Claude
package is unchanged. Never paste passwords or keys into a conversation.

Open https://platform.aileron-tech.com/console, select Wingbox in the MCP
playground, provide the account key, choose a source ZIP, and upload it. The
service accepts 10 MiB compressed, 50 MiB expanded and at most 2,000 entries.
Leave out `.git`, `.wingbox`, symbolic links and credentials. Uploading source
sends it to Aileron's hosted service. Snapshots belong to the authenticated
account; the latest successful upload is selected for subsequent queries.

## Tools and limits

The 13 tools are `build_graph`, `analyze_impact`, `describe_module`, `list_files`,
`read_source`, `search_source`, `find_definitions`, `find_usages`,
`list_dependencies`, `trace_calls`, `list_layers`, `check_boundaries`, and
`query_graph`. Start with a module or impact query, then read the relevant source.

ZIP uploads do not preserve Git history. `list_changes` is unavailable and
`diff-functions` queries return a capability error. The hosted graph does not
sync local edits; upload another ZIP to analyze a newer source snapshot.

The local skill runs `wingbox build .`, graph discovery and impact queries in the
selected working tree. Hosted MCP remains usable without a local executor. The
full local plugin in `plugins/wingbox` retains its existing behavior. This package
installs no executable, hook or local MCP. Five positive and three negative
hosted review cases use the prepared synthetic snapshot. Their expected caller
result preserves the observed module-level fallback; no ChatGPT prompt run is
claimed. The video demonstrates actual API-key playground operations; OAuth
protocol and client connection evidence are separate.

[Privacy](https://platform.aileron-tech.com/privacy) |
[Support](https://github.com/aileron-tech/wingbox/issues)

## OpenAI package setup

The hosted OpenAI package is named `wingbox-hosted` with display name **Wingbox**.
OpenAI does not allow an existing local MCP entry to change to remote HTTP; the
separate package keeps the local `wingbox` package available. The Claude plugin
keeps its existing `wingbox` identity.

The hosted OpenAI archive declares OAuth with the registered public client
`aileron-openai-wingbox`. Its metadata version is independent of the local CLI
release. The platform must register the exact redirect URL shown by the client
before that connection can complete. Uploading the archive alone does not
establish a working OAuth connection.
