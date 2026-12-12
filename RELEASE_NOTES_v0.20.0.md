# Wingbox 0.20.0

Wingbox 0.20.0 introduces the `wingbox-arch` formal architecture rule engine, zero-config ratchet baselines, fast touched-file delta verification for coding agents, Schema v2 export persistence, and lazy tree-sitter grammar loading.

## Highlights

- **Formal `arch:` Schema v2 (`.wingbox/config.yaml`)**: Declare `modules`, ordered `layers` (with single-file `pins` requiring an explicit `reason`), closed or open `allow` matrices, `forbid` rules, `acyclic` SCC rules (`modules`, `layers`, `files`), `public_exports` barrel/entrypoint boundaries, `required` edges, and `ratchet` policies without breaking existing `.wingbox/config.yaml` files.
- **Ratchet Auto-Inference (`wingbox arch init --ratchet`)**: Infers workspace modules, public entrypoints, intra-part layers, and cross-module allow rules from the code graph, grandfathering existing architectural debt into `.wingbox/baseline.sexp` (`strict-shrink` mode) so only new violations fail.
- **Fast Delta Verification (`wingbox arch check`)**: Supports `--files <paths>`, `--diff [REF]`, `--strict` (fails with exit code 2 on stale baselines), and `--format json|sexp|human`. Emits structured `ARCH001`..`ARCH007` diagnostics (`layer-inversion`, `forbidden-edge`, `unlisted-edge`, `deep-import`, `cycle`, `capability`, `missing-required`) with exact `file`, `line`, `rule`, and graph-resolved remediation hints (such as public barrel entrypoints or permitted abstract ports). Also adds `wingbox arch ratchet --shrink`.
- **Schema v2 Index Export Metadata**: `.wingbox/index.sexp` now persists `(export <sid> (<names...>) [:abstract (<ports...>)])` metadata while remaining fully backward-compatible with `:schema 1` readers and existing query output formats.
- **Cross-Part Evaluators and Line Preservation**: `scripts/code_graph_search.py` adds cross-part/monorepo rule evaluation, deep-import checks, enforced Tarjan SCC acyclicity checks, `BoundaryBreak.lines`, and `boundaries --lines`.
- **Lazy Tree-Sitter Grammar Loading**: Tree-sitter language grammars are now loaded on demand (`@lru_cache(maxsize=1)`), eliminating the eager multi-grammar startup tax for CLI commands and single-language repositories.
- **Codex `apply_patch` Hook Support**: `wingbox hook dirty` now recognizes Codex `apply_patch` / `ApplyPatch` payloads (multi-file dict and freeform patch strings) alongside Claude Code `Edit|Write|MultiEdit`.
- **Interactive Installer Global Gitignore**: Added the Global Git ignore option (`wingbox install --global-gitignore`).

## Verification

- Full test suite: 892 tests executed under the Wingbox Python environment (0 failures).
- End-to-end multi-package TypeScript monorepo CLI smoke test verified: `wingbox build .` -> `wingbox arch init --ratchet` -> `wingbox arch check --format json` (exit 0) -> introduce forbidden cross-module deep import -> `wingbox arch check --files packages/core/src/math.ts --format json` (exit 1, `ARCH003`/`ARCH004`/`ARCH005` with exact line number and concrete remediation hints).
