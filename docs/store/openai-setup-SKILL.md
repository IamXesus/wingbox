---
name: wingbox-setup
description: Choose and prepare the local Wingbox CLI or hosted OAuth MCP workflow, using the repository or snapshot the user intends to inspect.
---

# Choose the source and execution path

Default: derive the route from the user's source and available tools. An
explicit local checkout with an available terminal uses
[wingbox-cli](../wingbox-cli/SKILL.md). An explicit hosted request or existing
uploaded account snapshot uses [wingbox](../wingbox/SKILL.md) and its declared
OAuth MCP. If neither source is clear, ask one short choice: a local repository
or the hosted snapshot. Do not silently upload local source or switch corpora.

For local setup, check the installed `wingbox` command and build the selected
repository once when needed. For hosted setup, use the client's OAuth flow,
then list the selected snapshot's files. If tools report `upload_required`,
explain the existing platform ZIP upload workflow in the hosted skill. Source
sent there is processed by the hosted service. Never ask for secrets in chat.

Return the selected route and source scope, then run a small read-only graph
query. If a local terminal is unavailable, state that limit; hosted MCP remains
usable with the connected account. If neither is configured, explain the one
missing prerequisite and continue independent preparation.
