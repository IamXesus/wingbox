---
name: wingbox-cli
description: Inspect a local working tree with the Wingbox CLI when a terminal is available; build its graph, find code, inspect dependencies and assess changes before editing.
---

# Wingbox local CLI

Use this path when the user selected a local repository and a terminal is
available. Check `command -v wingbox` and `wingbox --version`. The executable
is installed separately; if missing, install the open-source package using
`pipx install wingbox` or `uv tool install wingbox` when the user has chosen
local setup. The plugin ZIP does not include an executable or local MCP server.

Work in the exact repository selected by the user. Build its graph once:

```sh
WINGBOX_JOBS=1 wingbox build .
wingbox quick "authentication"
wingbox impact src/example.py
wingbox usages src/example.py::example_function
```

Run only one build at a time. Before source reads, use `quick` or `search`,
then `analyze` on the module it names. Before edits, run `impact` and use the
reported dependents to choose affected tests. Use `source` for named passages,
`grep` for source text, `find_function` or `find_type` for definitions, and
`find_callers`, `find_calls` or `find_callchain` for call relationships. Add
`--json` when another program consumes the answer.

On an actual local Git checkout, `wingbox diff_functions HEAD` reports changed
functions relative to HEAD. Do not apply that claim to hosted ZIP snapshots.
A stale or partial graph is not proof of no dependencies: report the limit and
inspect the named source. Local Wingbox processing stays in this working tree;
no source upload is part of this workflow. The hosted route is a separate choice.
