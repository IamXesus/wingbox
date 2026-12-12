---
name: wingbox
description: >
  Inspect the code graph of an uploaded source snapshot before reading or changing code.
  Use for impact analysis, finding definitions and usages, tracing calls, and understanding
  dependencies and architecture boundaries in large repositories and monorepos.
---

# Wingbox hosted code graph

Use this skill for an explicit hosted snapshot. For a local working tree with
a terminal, use [wingbox-cli](../wingbox-cli/SKILL.md); when the source is unclear,
use [wingbox-setup](../wingbox-setup/SKILL.md). Do not upload source automatically.

Use the declared Wingbox MCP tools for the active source snapshot in the user's
Aileron account. The hosted service processes uploaded source on Aileron's servers.
It does not read the user's local working directory or automatically sync edits.

## Start with the source

If a tool returns `upload_required`, direct the user to
https://platform.aileron-tech.com/console: select Wingbox in the MCP playground,
provide the account's API key in its key field, choose a source ZIP, and upload it.
The ZIP limit is 10 MiB compressed, 50 MiB expanded and 2,000 entries. Exclude
`.git`, `.wingbox`, symbolic links and credentials. A successful upload selects
a new snapshot; earlier successful snapshots remain stored in the account.

Connect through the client's OAuth flow for the user's Aileron account. Never
ask the user to paste passwords, access tokens or API keys into the conversation.
When authentication or entitlement fails, direct the user to their platform account.
The platform upload form still accepts the account's API key in its dedicated field.

## Answer from the graph

Default: query the graph first, then read the source locations the answer names.

- Use `describe_module` to locate a feature and understand its module.
- Use `analyze_impact` before recommending changes to a file.
- Use `find_definitions` and `find_usages` for symbols.
- Use `list_dependencies` and `trace_calls` for dependency and call paths.
- Use `search_source` for text and `read_source` for the relevant source lines.
- Use `list_files`, `list_layers` and `check_boundaries` for the broader structure.
- Use `query_graph` only when combining graph selections answers the question.
- Use `build_graph` to rebuild the selected snapshot's graph when needed.

There are 13 hosted tools. ZIP snapshots contain no original Git history:
`list_changes` is unavailable, and a `diff-functions` graph expression is a
capability error. Do not infer changed files or Git revisions from an empty answer.

A call query may report a module-level fallback when no LSP function-call edges
are present. Keep that qualification; do not turn it into exact function callers.

State the selected source's limits when reporting results. A graph miss is not
proof that a symbol has no dependents. Explain errors and unsupported languages;
read only the relevant source passages to verify an interpretation. Changes to
local files become visible only after another successful ZIP upload. The local
Wingbox CLI and full local plugin remain separate options for a live working tree.
