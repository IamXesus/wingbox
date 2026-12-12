# Wingbox hosted code graph

Inspect the code graph of an uploaded source snapshot: what a change touches,
where definitions live, who uses them, and how modules depend on each other.
This directory package connects to https://wingbox.aileron-tech.com/mcp.
Its identifier remains `wingbox` and its folder remains `plugins/wingbox-skill`
so the existing directory submission can be updated.

## Connect and upload

Enter the shared Aileron API key in the client's required masked **Aileron API
key** field. The client sends it in `X-Api-Key`; never paste it into a chat.
Manage the account and key at https://platform.aileron-tech.com.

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

The full local plugin in `plugins/wingbox` and the local CLI retain their
existing behavior. This hosted package installs no executable, hook or local MCP.

[Privacy](https://platform.aileron-tech.com/privacy) |
[Support](https://github.com/aileron-tech/wingbox/issues)
