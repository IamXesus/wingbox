"""Formal architecture verification and ratchet onboarding engine (`wingbox arch`).

Implements:
- `init_arch_ratchet(...)`: zero-config brownfield onboarding that infers modules,
  public entrypoints, intra-module layer ranks, closed/open allow matrices,
  acyclicity rules, and grandfathers existing legacy debt into `.wingbox/baseline.sexp`.
- `check_arch(...)`: evaluates `forbid`, `layers`, `allow` (closed-world), `public_exports`,
  `acyclic` (iterative Tarjan SCC + cycle-ratchet), `capabilities`, and `required` rules
  with optional `--files` / `--diff` in-memory overlay and `--strict` ratchet checking.
- Structured `ARCH001..ARCH007` diagnostics with concrete remediation hints in
  `json`, `sexp`, and `human` formats.
"""
from __future__ import annotations

import datetime
import functools
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .baseline import Acceptance, terms_of, terms_sexp
from .capabilities import detect as scan_capabilities
from .config import (
    CONFIG_FILE,
    AcyclicRuleConfig,
    AllowRuleConfig,
    ArchConfig,
    ConfigErr,
    ConfigOk,
    ForbidRuleConfig,
    LayerGroupConfig,
    LayerRankConfig,
    ModuleConfig,
    PinConfig,
    PublicExportsConfig,
    RatchetConfig,
    RequiredEdgeConfig,
    parse_config,
    render_arch_config,
    render_config,
)
from .detect import is_test_file
from .facts import BASELINE_FILE
from .library import load_library
from .plan import detect_plan
from .repository import list_files, text_reader
from .sexp import keyword, parse as parse_sexp_line, q

# ---------------------------------------------------------------------------
# Diagnostic codes and data types
# ---------------------------------------------------------------------------

VIOLATION_CODES: dict[str, tuple[str, int]] = {
    "layer-inversion": ("ARCH001", 9001),
    "forbidden-edge": ("ARCH002", 9002),
    "unlisted-edge": ("ARCH003", 9003),
    "deep-import": ("ARCH004", 9004),
    "cycle": ("ARCH005", 9005),
    "capability": ("ARCH006", 9006),
    "missing-required": ("ARCH007", 9007),
}

DEFAULT_TEST_GLOBS: tuple[str, ...] = (
    "**/*.test.ts",
    "**/*.spec.ts",
    "**/*.test.tsx",
    "**/*.spec.tsx",
    "**/*.test.js",
    "**/*.spec.js",
    "**/tests/**",
    "**/__tests__/**",
    "**/*_test.go",
    "**/test_*.py",
    "**/*_test.py",
)

_SHARED_MODULE_NAMES = frozenset({"shared", "common", "core", "types", "utils", "lib", "kernel"})
_TS_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
_BARREL_NAMES = (
    "src/index.ts",
    "src/index.tsx",
    "src/index.js",
    "src/public-api.ts",
    "index.ts",
    "index.tsx",
    "index.js",
    "src/lib.rs",
    "src/mod.rs",
    "mod.rs",
    "__init__.py",
)


@dataclass(frozen=True)
class RemediationTarget:
    kind: str  # port | entrypoint | module
    file: str = ""
    symbol: str = ""
    line: int = 0
    module_id: str = ""
    package_specifier: str = ""
    exported_symbols: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        if self.kind == "port":
            return {
                "kind": "port",
                "symbol": self.symbol,
                "file": self.file,
                "line": self.line,
            }
        if self.kind == "entrypoint":
            out: dict[str, Any] = {
                "kind": "entrypoint",
                "moduleId": self.module_id,
                "file": self.file,
                "exportedSymbols": list(self.exported_symbols),
            }
            if self.package_specifier:
                out["packageSpecifier"] = self.package_specifier
            return out
        out = {"kind": "module", "moduleId": self.module_id}
        if self.file:
            out["entrypointFile"] = self.file
        return out


@dataclass(frozen=True)
class ArchViolation:
    code: str
    numeric_code: int
    rule_id: str
    kind: str
    source_file: str
    target_file: str
    line: int
    column: int
    end_line: int
    end_column: int
    specifier: str
    source_module: str
    source_layer: str
    target_module: str
    target_layer: str
    type_only: bool
    message: str
    reason: str
    remediation: str
    suggested_targets: tuple[RemediationTarget, ...] = ()
    expired: bool = False
    baseline_key: tuple[str, ...] = ()
    cycle_members: tuple[str, ...] = ()
    cycle_edge_count: int = 0
    cycle_scope: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "numericCode": self.numeric_code,
            "ruleId": self.rule_id,
            "rule": self.rule_id,
            "kind": self.kind,
            "file": self.source_file,
            "sourceFile": self.source_file,
            "targetFile": self.target_file,
            "line": self.line,
            "column": self.column,
            "endLine": self.end_line,
            "endColumn": self.end_column,
            "specifier": self.specifier,
            "sourceModule": self.source_module,
            "sourceLayer": self.source_layer,
            "targetModule": self.target_module,
            "targetLayer": self.target_layer,
            "typeOnly": self.type_only,
            "message": self.message,
            "reason": self.reason,
            "remediation": self.remediation,
            "hint": self.remediation,
            "suggestedTargets": [t.to_dict() for t in self.suggested_targets],
        }


@dataclass(frozen=True)
class ArchCheckResult:
    status: str  # pass | fail | strict-fail | error
    workspace_root: str
    checked_files: tuple[str, ...]
    violations: tuple[ArchViolation, ...]
    baselined_count: int
    expired_count: int
    stale_baseline_count: int
    elapsed_ms: float
    exit_code: int
    error: str = ""
    stale_entries: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArchInitResult:
    status: str  # ok | error
    workspace_root: str
    config_path: str
    baseline_path: str
    modules_count: int
    layers_count: int
    allow_rules_count: int
    public_exports_count: int
    baselined_count: int
    active_violations_after: int
    dry_run: bool
    arch: Optional[ArchConfig] = None
    error: str = ""


@dataclass(frozen=True)
class NodeArchInfo:
    path: str
    module: str
    part: str
    layer: str
    rank: Optional[int]
    role: str  # source | test | composition-root | entrypoint | external
    tags: frozenset[str]


@dataclass(frozen=True)
class GraphEdge:
    source: str
    target: str
    line: int = 1
    column: int = 1
    end_line: int = 1
    end_column: int = 1
    specifier: str = ""
    kind: str = "import"  # import | type | re-export
    type_only: bool = False
    is_mock: bool = False


@dataclass(frozen=True)
class BaselineEntry:
    kind: str  # baseline | baseline-deep-import | baseline-cycle | baseline-capability
    key: tuple[str, ...]
    raw_line: str
    terms: Acceptance
    members: tuple[str, ...] = ()
    edge_count: int = 0
    scope: str = ""
    rule_id: str = ""


@dataclass(frozen=True)
class BaselineStore:
    entries: tuple[BaselineEntry, ...] = ()

    def match_edge(self, source: str, target: str, rule_id: str = "") -> Optional[BaselineEntry]:
        for entry in self.entries:
            if entry.kind == "baseline" and len(entry.key) >= 3:
                if entry.key[1] == source and entry.key[2] == target:
                    if not entry.rule_id or not rule_id or entry.rule_id == rule_id:
                        return entry
        return None

    def match_deep_import(self, source: str, target: str) -> Optional[BaselineEntry]:
        for entry in self.entries:
            if entry.kind == "baseline-deep-import" and len(entry.key) >= 3:
                if entry.key[1] == source and entry.key[2] == target:
                    return entry
        return None

    def match_cycle(self, rule_id: str, scope: str, members: frozenset[str], edge_count: int) -> tuple[Optional[BaselineEntry], bool]:
        """Returns (matching_entry, covered).
        If members <= base.members and edge_count <= base.edge_count: covered=True.
        If members overlap or expand a baselined cycle: returns (entry, False).
        """
        for entry in self.entries:
            if entry.kind != "baseline-cycle":
                continue
            if entry.rule_id and rule_id and entry.rule_id != rule_id:
                continue
            if entry.scope and scope and entry.scope != scope:
                continue
            base_members = frozenset(entry.members)
            if members <= base_members and edge_count <= entry.edge_count:
                return entry, True
        return None, False

    def match_capability(self, source: str, capability: str) -> Optional[BaselineEntry]:
        for entry in self.entries:
            if entry.kind == "baseline-capability" and len(entry.key) >= 3:
                if entry.key[1] == source and entry.key[2] == capability:
                    return entry
        return None


# ---------------------------------------------------------------------------
# Pure glob and selector helpers
# ---------------------------------------------------------------------------

@functools.lru_cache(maxsize=2048)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile a POSIX glob supporting `**`, `*`, and `?`."""
    pat = pattern.replace("\\", "/").strip("/")
    i = 0
    out: list[str] = ["^"]
    n = len(pat)
    while i < n:
        ch = pat[i]
        if ch == "*":
            if i + 1 < n and pat[i + 1] == "*":
                if i + 2 < n and pat[i + 2] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                    continue
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def match_glob(path: str, pattern: str) -> bool:
    norm = path.replace("\\", "/").lstrip("./")
    pat = pattern.replace("\\", "/").lstrip("./")
    if pat in ("*", "**", "**/*"):
        return True
    if _compile_glob(pat).match(norm) is not None:
        return True
    # Also allow directory prefix matching when pattern has no wildcard
    if "*" not in pat and "?" not in pat and norm.startswith(pat.rstrip("/") + "/"):
        return True
    return False


def matches_selector(node: NodeArchInfo, selector: str) -> bool:
    """Evaluate a selector against a node."""
    sel = selector.strip()
    if not sel:
        return False
    if sel == "*":
        return node.role != "external"
    if sel.startswith("pkg:"):
        if node.role != "external":
            return False
        return match_glob(node.path, sel)
    if node.role == "external":
        return False
    if sel.startswith("tag:"):
        return sel[4:] in node.tags
    if sel.startswith("path:"):
        return match_glob(node.path, sel[5:])
    if "#" in sel:
        mod_part, layer_part = sel.split("#", 1)
        mod_ok = mod_part == "*" or node.module == mod_part
        layer_ok = layer_part == "*" or node.layer == layer_part
        return mod_ok and layer_ok
    return node.module == sel


def _matches_any_selector(node: NodeArchInfo, selectors: Sequence[str]) -> bool:
    return any(matches_selector(node, s) for s in selectors)


# ---------------------------------------------------------------------------
# Baseline S-exp parsing & rendering
# ---------------------------------------------------------------------------

def _parse_nested_list_after(line: str, kw: str) -> tuple[str, ...]:
    """Extract items inside `:members ("a" "b")` from an S-expression line."""
    marker = f":{kw} ("
    idx = line.find(marker)
    if idx < 0:
        return ()
    start = idx + len(marker)
    depth = 1
    pos = start
    while pos < len(line) and depth > 0:
        if line[pos] == "(":
            depth += 1
        elif line[pos] == ")":
            depth -= 1
            if depth == 0:
                break
        pos += 1
    inner = line[start:pos]
    return tuple(parse_sexp_line(f"({inner})"))


def parse_baseline_sexp(text: str) -> BaselineStore:
    """Parse `.wingbox/baseline.sexp` supporting both v0.19 and schema v2 entries."""
    entries: list[BaselineEntry] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        tokens = parse_sexp_line(stripped)
        if not tokens:
            continue
        head = tokens[0]
        if head == "baseline" and len(tokens) >= 4:
            part, src, tgt = tokens[1], tokens[2], tokens[3]
            rule_id = keyword(tokens, "rule", "") or ""
            terms = terms_of(tokens[4:])
            entries.append(BaselineEntry(
                kind="baseline",
                key=(part, src, tgt),
                raw_line=stripped,
                terms=terms,
                rule_id=rule_id,
            ))
        elif head == "baseline-deep-import" and len(tokens) >= 4:
            mod, src, tgt = tokens[1], tokens[2], tokens[3]
            terms = terms_of(tokens[4:])
            entries.append(BaselineEntry(
                kind="baseline-deep-import",
                key=(mod, src, tgt),
                raw_line=stripped,
                terms=terms,
            ))
        elif head == "baseline-cycle" and len(tokens) >= 2:
            rule_id = tokens[1]
            scope = keyword(tokens, "scope", "modules") or "modules"
            members = _parse_nested_list_after(stripped, "members")
            ec_raw = keyword(tokens, "edge-count", "0") or "0"
            try:
                edge_count = int(ec_raw)
            except ValueError:
                edge_count = 0
            terms = terms_of(tokens[2:])
            entries.append(BaselineEntry(
                kind="baseline-cycle",
                key=(rule_id, scope, *sorted(members)),
                raw_line=stripped,
                terms=terms,
                members=tuple(sorted(members)),
                edge_count=edge_count,
                scope=scope,
                rule_id=rule_id,
            ))
        elif head == "baseline-capability" and len(tokens) >= 4:
            part, mod, cap = tokens[1], tokens[2], tokens[3]
            terms = terms_of(tokens[4:])
            entries.append(BaselineEntry(
                kind="baseline-capability",
                key=(part, mod, cap),
                raw_line=stripped,
                terms=terms,
            ))
    return BaselineStore(entries=tuple(entries))


def render_baseline_sexp(violations: Sequence[ArchViolation], today: str) -> str:
    """Deterministically serialize legacy violations into `.wingbox/baseline.sexp`."""
    lines: list[str] = [
        "; Wingbox architecture ratchet baseline (monotonically shrinking).",
        f"; Generated: {today} by `wingbox arch init --ratchet`.",
        "; Existing legacy violations grandfathered below; any NEW edge/cycle fails `wingbox arch check`.",
    ]
    fact_lines: set[str] = set()
    for v in violations:
        if v.kind == "missing-required":
            continue  # required edges are never grandfathered
        if v.kind in ("layer-inversion", "forbidden-edge", "unlisted-edge"):
            scope = v.source_module or "."
            fact_lines.add(
                f"(baseline {q(scope)} {q(v.source_file)} {q(v.target_file)} "
                f":rule {q(v.rule_id)} :kind {v.kind} :from arch-init :since {today})"
            )
        elif v.kind == "deep-import":
            ep = v.suggested_targets[0].file if v.suggested_targets else ""
            ep_part = f" :entrypoint {q(ep)}" if ep else ""
            fact_lines.add(
                f"(baseline-deep-import {q(v.source_module or '.')} {q(v.source_file)} {q(v.target_file)} "
                f":target-module {q(v.target_module)}{ep_part} :from arch-init :since {today})"
            )
        elif v.kind == "cycle":
            members_str = " ".join(q(m) for m in sorted(v.cycle_members))
            fact_lines.add(
                f"(baseline-cycle {q(v.rule_id)} :scope {v.cycle_scope or 'modules'} "
                f":members ({members_str}) :edge-count {v.cycle_edge_count} :from arch-init :since {today})"
            )
        elif v.kind == "capability":
            cap = v.specifier or v.rule_id
            fact_lines.add(
                f"(baseline-capability {q(v.source_module or '.')} {q(v.source_file)} {cap} "
                f":line {v.line} :from arch-init :since {today})"
            )
    lines.extend(sorted(fact_lines))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Node labeling under ArchConfig
# ---------------------------------------------------------------------------

def _is_test_path(path: str, arch: ArchConfig) -> bool:
    globs = arch.tests if arch.tests else DEFAULT_TEST_GLOBS
    return any(match_glob(path, g) for g in globs)


def _resolve_module(path: str, modules: Sequence[ModuleConfig]) -> Optional[ModuleConfig]:
    """Longest matching root prefix, ties broken by glob specificity then declaration order."""
    candidates: list[tuple[int, int, int, ModuleConfig]] = []
    norm = path.replace("\\", "/").lstrip("./")
    for idx, mod in enumerate(modules):
        root = mod.root.strip("/")
        in_root = root in ("", ".") or norm == root or norm.startswith(root + "/")
        glob_hit = bool(mod.globs) and any(match_glob(norm, g) for g in mod.globs)
        if mod.globs:
            if not glob_hit:
                continue
            specificity = 1
        else:
            if not in_root:
                continue
            specificity = 0
        root_len = 0 if root in ("", ".") else len(root)
        candidates.append((root_len, specificity, -idx, mod))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return candidates[0][3]


def _resolve_layer_for_path(
    path: str,
    module_id: str,
    arch: ArchConfig,
    fallback_part: str = "",
    fallback_layer: str = "",
    fallback_rank: Optional[int] = None,
) -> tuple[str, Optional[int], bool]:
    """Returns (layer_id, rank, is_composition_root)."""
    norm = path.replace("\\", "/").lstrip("./")
    for group in arch.layers:
        in_scope = False
        prefix = ""
        if group.module and group.module == module_id:
            in_scope = True
        if group.part:
            part_root = group.part.strip("/")
            if part_root in ("", ".") or norm.startswith(part_root + "/"):
                in_scope = True
                prefix = "" if part_root in ("", ".") else part_root + "/"
        if not in_scope:
            continue

        rel_in_part = norm[len(prefix):] if prefix and norm.startswith(prefix) else norm

        # 1. Single-file pins first
        for rank_cfg in group.ranks:
            for pin in rank_cfg.pins:
                pfile = pin.file.lstrip("./")
                if norm == pfile or rel_in_part == pfile:
                    return rank_cfg.id, rank_cfg.rank, False

        # 2. Composition roots
        for cr in group.composition_roots:
            if match_glob(norm, cr) or match_glob(rel_in_part, cr):
                return "composition", None, True

        # 3. Longest matching path glob
        best: Optional[tuple[int, LayerRankConfig]] = None
        for rank_cfg in group.ranks:
            for pat in rank_cfg.paths:
                if match_glob(rel_in_part, pat) or match_glob(norm, pat):
                    score = len(pat)
                    if best is None or score > best[0]:
                        best = (score, rank_cfg)
        if best is not None:
            return best[1].id, best[1].rank, False

    return fallback_layer, fallback_rank, False


def build_node_arch_map(
    file_paths: Sequence[str],
    arch: ArchConfig,
    graph: Any = None,
) -> dict[str, NodeArchInfo]:
    """Assign deterministic NodeArchInfo to every file path in the workspace."""
    entrypoints: set[str] = set()
    for pub in arch.public_exports:
        for ep in pub.entrypoints:
            entrypoints.add(ep.replace("\\", "/").lstrip("./"))

    # Map graph labels if available as fallback
    graph_labels: dict[str, tuple[str, str, Optional[int]]] = {}
    if graph is not None and hasattr(graph, "labels"):
        import code_graph_search as _cgs  # type: ignore

        for nid, lbl in graph.labels.items():
            fpath = _cgs.module_file(graph, nid).replace("\\", "/")
            part_ranks = graph.arch_ranks.get(lbl.part, {})
            graph_labels[fpath] = (lbl.part, lbl.layer, part_ranks.get(lbl.layer))

    result: dict[str, NodeArchInfo] = {}
    for raw_path in file_paths:
        path = raw_path.replace("\\", "/").lstrip("./")
        if path.startswith("pkg:"):
            result[path] = NodeArchInfo(
                path=path, module="", part="", layer="external", rank=-1, role="external", tags=frozenset(),
            )
            continue
        mod = _resolve_module(path, arch.modules)
        mod_id = mod.id if mod else ""
        tags = frozenset(mod.tags) if mod else frozenset()
        fb_part, fb_layer, fb_rank = graph_labels.get(path, ("", "", None))
        is_test = _is_test_path(path, arch)
        if is_test:
            result[path] = NodeArchInfo(
                path=path, module=mod_id, part=fb_part or (mod.root if mod else "."),
                layer="", rank=None, role="test", tags=tags,
            )
            continue
        layer_id, rank_val, is_comp = _resolve_layer_for_path(path, mod_id, arch, fb_part, fb_layer, fb_rank)
        if is_comp:
            role = "composition-root"
        elif path in entrypoints:
            role = "entrypoint"
        else:
            role = "source"
        result[path] = NodeArchInfo(
            path=path,
            module=mod_id,
            part=fb_part or (mod.root if mod else "."),
            layer=layer_id,
            rank=rank_val,
            role=role,
            tags=tags,
        )
    return result


# ---------------------------------------------------------------------------
# Fast overlay import extractor (pure Python, zero tree-sitter import)
# ---------------------------------------------------------------------------

_TS_IMPORT_RE = re.compile(
    r"""^\s*(?P<kind>import|export)\s+(?:(?P<type>type)\s+)?(?:[^'"]*?\s+from\s+)?['"](?P<spec>[^'"]+)['"]""",
    re.MULTILINE,
)
_TS_REQUIRE_RE = re.compile(r"""\brequire\s*\(\s*['"](?P<spec>[^'"]+)['"]\s*\)""")
_TS_MOCK_RE = re.compile(r"""\b(?:vi|jest)\.mock\s*\(\s*['"](?P<spec>[^'"]+)['"]""")
_PY_FROM_RE = re.compile(r"""^\s*from\s+(?P<mod>\.+[A-Za-z0-9_.]*|[A-Za-z0-9_.]+)\s+import\s+(?P<names>[^\n#]+)""", re.MULTILINE)
_PY_IMPORT_RE = re.compile(r"""^\s*import\s+(?P<mod>[A-Za-z0-9_.]+)""", re.MULTILINE)
_GO_IMPORT_SINGLE_RE = re.compile(r"""^\s*import\s+(?:[A-Za-z0-9_.]+\s+)?["'](?P<spec>[^"']+)["']""", re.MULTILINE)
_GO_IMPORT_BLOCK_RE = re.compile(r"""import\s*\((?P<body>[^)]*)\)""", re.MULTILINE | re.DOTALL)
_RUST_USE_RE = re.compile(r"""^\s*(?:pub\s+)?use\s+(?P<spec>[A-Za-z0-9_:]+)(?:::\{[^}]*\})?\s*;""", re.MULTILINE)


def _strip_c_comments_preserve_lines(text: str) -> str:
    """Replace // and /* */ comments with spaces while keeping line/col offsets intact."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str: Optional[str] = None
    while i < n:
        ch = text[i]
        if in_str is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            out.append("  ")
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            if i < n:
                out.append("  ")
                i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _line_col_at(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    last_nl = text.rfind("\n", 0, offset)
    col = offset - last_nl
    return line, col


def _discover_workspace_packages(root: str) -> dict[str, tuple[str, str]]:
    """Map npm package name -> (package_dir_rel, main_entry_rel)."""
    mapping: dict[str, tuple[str, str]] = {}
    root_path = Path(root)
    candidates = [root_path / "package.json"]
    for sub in ("packages", "apps", "applications", "services", "libs", "modules"):
        sub_dir = root_path / sub
        if sub_dir.is_dir():
            for child in sorted(sub_dir.iterdir()):
                pj = child / "package.json"
                if pj.is_file():
                    candidates.append(pj)
    for pj in candidates:
        if not pj.is_file():
            continue
        try:
            data = json.loads(pj.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        rel_dir = os.path.relpath(str(pj.parent), root).replace(os.sep, "/")
        if rel_dir == ".":
            rel_dir = ""
        entry = ""
        for field in ("source", "main", "module", "types"):
            val = data.get(field)
            if isinstance(val, str) and val.strip():
                cand = os.path.normpath(os.path.join(rel_dir, val)).replace(os.sep, "/")
                if (root_path / cand).is_file():
                    entry = cand
                    break
        if not entry:
            for barrel in _BARREL_NAMES:
                cand = f"{rel_dir}/{barrel}" if rel_dir else barrel
                if (root_path / cand).is_file():
                    entry = cand
                    break
        mapping[name] = (rel_dir, entry)
    return mapping


def _resolve_ts_specifier(
    root: str,
    source_file: str,
    specifier: str,
    known_files: set[str],
    ws_packages: Mapping[str, tuple[str, str]],
) -> str:
    """Resolve a TS/JS import specifier to a repo-relative path or `pkg:npm/<name>`."""
    root_path = Path(root)

    def _probe(base_rel: str) -> Optional[str]:
        norm = os.path.normpath(base_rel).replace(os.sep, "/").lstrip("./")
        if norm.startswith(".."):
            return None
        candidates = [norm]
        # ESM .js -> .ts mapping
        if norm.endswith(".js"):
            stem = norm[:-3]
            candidates.extend([stem + ".ts", stem + ".tsx"])
        elif norm.endswith(".mjs"):
            candidates.append(norm[:-4] + ".mts")
        for ext in _TS_EXTENSIONS:
            candidates.append(norm + ext)
        for ext in _TS_EXTENSIONS:
            candidates.append(f"{norm}/index{ext}")
        for cand in candidates:
            if cand in known_files or (root_path / cand).is_file():
                return cand
        return None

    if specifier.startswith("."):
        src_dir = os.path.dirname(source_file)
        hit = _probe(os.path.join(src_dir, specifier))
        if hit:
            return hit
        return os.path.normpath(os.path.join(src_dir, specifier)).replace(os.sep, "/")

    # Check workspace packages (exact or subpath)
    for pkg_name, (pkg_dir, pkg_entry) in sorted(ws_packages.items(), key=lambda kv: -len(kv[0])):
        if specifier == pkg_name:
            return pkg_entry or (f"{pkg_dir}/src/index.ts" if pkg_dir else "src/index.ts")
        if specifier.startswith(pkg_name + "/"):
            sub = specifier[len(pkg_name) + 1:]
            for base in (f"{pkg_dir}/{sub}", f"{pkg_dir}/src/{sub}"):
                hit = _probe(base.lstrip("/"))
                if hit:
                    return hit
            return f"{pkg_dir}/{sub}".lstrip("/")

    # External npm package
    parts = specifier.split("/")
    if specifier.startswith("@") and len(parts) >= 2:
        pkg_id = f"{parts[0]}/{parts[1]}"
    else:
        pkg_id = parts[0]
    return f"pkg:npm/{pkg_id}"


def _resolve_py_specifier(root: str, source_file: str, mod_spec: str, known_files: set[str]) -> str:
    root_path = Path(root)
    if mod_spec.startswith("."):
        dots = len(mod_spec) - len(mod_spec.lstrip("."))
        rest = mod_spec[dots:]
        base = os.path.dirname(source_file)
        for _ in range(dots - 1):
            base = os.path.dirname(base)
        rel = os.path.join(base, *rest.split(".")) if rest else base
        for cand in (f"{rel}.py", f"{rel}/__init__.py"):
            norm = os.path.normpath(cand).replace(os.sep, "/").lstrip("./")
            if norm in known_files or (root_path / norm).is_file():
                return norm
        return os.path.normpath(rel).replace(os.sep, "/").lstrip("./")

    rel = mod_spec.replace(".", "/")
    for prefix in ("", "src/"):
        for cand in (f"{prefix}{rel}.py", f"{prefix}{rel}/__init__.py"):
            if cand in known_files or (root_path / cand).is_file():
                return cand
    top = mod_spec.split(".", 1)[0]
    return f"pkg:pypi/{top}"


def extract_overlay_edges(
    root: str,
    source_file: str,
    known_files: set[str],
    ws_packages: Mapping[str, tuple[str, str]],
) -> list[GraphEdge]:
    """Fast pure-Python import extractor for a single file on disk (with line/col)."""
    full = os.path.join(root, source_file)
    try:
        text = Path(full).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    ext = os.path.splitext(source_file)[1].lower()
    edges: list[GraphEdge] = []

    if ext in _TS_EXTENSIONS:
        cleaned = _strip_c_comments_preserve_lines(text)
        mocked_specs = {m.group("spec") for m in _TS_MOCK_RE.finditer(cleaned)}
        for m in _TS_IMPORT_RE.finditer(cleaned):
            spec = m.group("spec")
            line, col = _line_col_at(cleaned, m.start())
            end_line, end_col = _line_col_at(cleaned, m.end())
            is_type = bool(m.group("type"))
            ekind = "re-export" if m.group("kind") == "export" else ("type" if is_type else "import")
            target = _resolve_ts_specifier(root, source_file, spec, known_files, ws_packages)
            edges.append(GraphEdge(
                source=source_file, target=target, line=line, column=col,
                end_line=end_line, end_column=end_col, specifier=spec,
                kind=ekind, type_only=is_type, is_mock=spec in mocked_specs,
            ))
        for m in _TS_REQUIRE_RE.finditer(cleaned):
            spec = m.group("spec")
            line, col = _line_col_at(cleaned, m.start())
            end_line, end_col = _line_col_at(cleaned, m.end())
            target = _resolve_ts_specifier(root, source_file, spec, known_files, ws_packages)
            edges.append(GraphEdge(
                source=source_file, target=target, line=line, column=col,
                end_line=end_line, end_column=end_col, specifier=spec,
                kind="import", type_only=False, is_mock=spec in mocked_specs,
            ))
    elif ext == ".py":
        in_type_checking = False
        tc_indent = -1
        for lineno, raw_line in enumerate(text.splitlines(), start=1):
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(raw_line) - len(raw_line.lstrip(" "))
            if re.match(r"^if\s+(?:typing\.)?TYPE_CHECKING\s*:", stripped):
                in_type_checking = True
                tc_indent = indent
                continue
            if in_type_checking and indent <= tc_indent:
                in_type_checking = False
            m_from = _PY_FROM_RE.match(raw_line)
            if m_from:
                spec = m_from.group("mod")
                target = _resolve_py_specifier(root, source_file, spec, known_files)
                edges.append(GraphEdge(
                    source=source_file, target=target, line=lineno, column=indent + 1,
                    end_line=lineno, end_column=len(raw_line) + 1, specifier=spec,
                    kind="type" if in_type_checking else "import", type_only=in_type_checking,
                ))
                continue
            m_imp = _PY_IMPORT_RE.match(raw_line)
            if m_imp:
                spec = m_imp.group("mod")
                target = _resolve_py_specifier(root, source_file, spec, known_files)
                edges.append(GraphEdge(
                    source=source_file, target=target, line=lineno, column=indent + 1,
                    end_line=lineno, end_column=len(raw_line) + 1, specifier=spec,
                    kind="type" if in_type_checking else "import", type_only=in_type_checking,
                ))
    elif ext == ".go":
        cleaned = _strip_c_comments_preserve_lines(text)
        for m in _GO_IMPORT_SINGLE_RE.finditer(cleaned):
            spec = m.group("spec")
            line, col = _line_col_at(cleaned, m.start())
            edges.append(GraphEdge(
                source=source_file, target=f"pkg:go/{spec}", line=line, column=col,
                end_line=line, end_column=col + len(spec), specifier=spec,
            ))
        for m in _GO_IMPORT_BLOCK_RE.finditer(cleaned):
            body = m.group("body")
            base_offset = m.start("body")
            for sm in re.finditer(r'["\']([^"\']+)["\']', body):
                spec = sm.group(1)
                line, col = _line_col_at(cleaned, base_offset + sm.start())
                edges.append(GraphEdge(
                    source=source_file, target=f"pkg:go/{spec}", line=line, column=col,
                    end_line=line, end_column=col + len(spec), specifier=spec,
                ))
    elif ext == ".rs":
        cleaned = _strip_c_comments_preserve_lines(text)
        for m in _RUST_USE_RE.finditer(cleaned):
            spec = m.group("spec")
            line, col = _line_col_at(cleaned, m.start())
            if spec.startswith("crate::"):
                rel = "src/" + spec[len("crate::"):].replace("::", "/")
                target = next((c for c in (f"{rel}.rs", f"{rel}/mod.rs") if c in known_files), f"pkg:cargo/{spec}")
            else:
                target = f"pkg:cargo/{spec.split('::', 1)[0]}"
            edges.append(GraphEdge(
                source=source_file, target=target, line=line, column=col,
                end_line=line, end_column=col + len(spec), specifier=spec,
            ))

    return edges


# ---------------------------------------------------------------------------
# Iterative Tarjan SCC
# ---------------------------------------------------------------------------

def tarjan_scc(adjacency: Mapping[str, set[str]]) -> list[list[str]]:
    """Iterative Tarjan's strongly connected components algorithm (returns SCCs sorted deterministically)."""
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    sccs: list[list[str]] = []

    nodes = sorted(set(adjacency.keys()) | {t for targets in adjacency.values() for t in targets})
    for start in nodes:
        if start in indices:
            continue
        call_stack: list[tuple[str, list[str], int]] = [(start, sorted(adjacency.get(start, ())), 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        stack.append(start)
        on_stack.add(start)

        while call_stack:
            v, neighbors, nidx = call_stack[-1]
            if nidx < len(neighbors):
                call_stack[-1] = (v, neighbors, nidx + 1)
                w = neighbors[nidx]
                if w not in indices:
                    indices[w] = lowlink[w] = index_counter
                    index_counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, sorted(adjacency.get(w, ())), 0))
                elif w in on_stack:
                    if indices[w] < lowlink[v]:
                        lowlink[v] = indices[w]
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[v] < lowlink[parent]:
                        lowlink[parent] = lowlink[v]
                if lowlink[v] == indices[v]:
                    comp: list[str] = []
                    while True:
                        w = stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    sccs.append(sorted(comp))

    sccs.sort(key=lambda c: (len(c), c))
    return sccs


# ---------------------------------------------------------------------------
# Remediation synthesis
# ---------------------------------------------------------------------------

def _find_ports_for_layer(
    graph: Any,
    node_map: Mapping[str, NodeArchInfo],
    part: str,
    allowed_layers: set[str],
    target_file: str,
) -> list[RemediationTarget]:
    """Scan graph entities for abstract interfaces (`ifc`) in permitted layers."""
    if graph is None or not hasattr(graph, "entities"):
        return []
    import code_graph_search as _cgs  # type: ignore

    # First check bases implemented by target classes
    target_bases: set[str] = set()
    for nid, ents in graph.entities.items():
        if _cgs.module_file(graph, nid).replace("\\", "/") == target_file:
            for e in ents:
                target_bases.update(e.bases)

    matches: list[RemediationTarget] = []
    fallbacks: list[RemediationTarget] = []
    seen_ports: set[tuple[str, str]] = set()
    abstract_exports = getattr(graph, "abstract_exports", {})
    for nid in sorted(graph.nodes):
        fpath = _cgs.module_file(graph, nid).replace("\\", "/").lstrip("./")
        ninfo = node_map.get(fpath)
        if ninfo is None or ninfo.part != part:
            continue
        if allowed_layers and ninfo.layer not in allowed_layers:
            continue
        for e in graph.entities.get(nid, ()):
            if e.kind == "ifc" and (fpath, e.name) not in seen_ports:
                seen_ports.add((fpath, e.name))
                rt = RemediationTarget(kind="port", symbol=e.name, file=fpath, line=e.line)
                if e.name in target_bases:
                    matches.append(rt)
                else:
                    fallbacks.append(rt)
        for port_name in abstract_exports.get(nid, ()):
            if (fpath, port_name) not in seen_ports:
                seen_ports.add((fpath, port_name))
                rt = RemediationTarget(kind="port", symbol=port_name, file=fpath, line=1)
                if port_name in target_bases:
                    matches.append(rt)
                else:
                    fallbacks.append(rt)
    return (matches or fallbacks)[:3]


def _find_composition_root(node_map: Mapping[str, NodeArchInfo], part: str) -> str:
    for path, info in sorted(node_map.items()):
        if info.part == part and info.role == "composition-root":
            return path
    return ""


def _entrypoints_for_module(arch: ArchConfig, module_id: str) -> tuple[str, ...]:
    for pub in arch.public_exports:
        if pub.module == module_id and pub.entrypoints:
            return pub.entrypoints
    return ()


# ---------------------------------------------------------------------------
# Core pure evaluation engine
# ---------------------------------------------------------------------------

def evaluate_arch(
    root: str,
    arch: ArchConfig,
    node_map: Mapping[str, NodeArchInfo],
    edges: Sequence[GraphEdge],
    baseline: BaselineStore,
    *,
    checked_files: Optional[set[str]] = None,
    strict: bool = False,
    today: Optional[str] = None,
    graph: Any = None,
    capabilities_by_file: Optional[Mapping[str, Sequence[tuple[str, int, str]]]] = None,
) -> ArchCheckResult:
    """Evaluate all formal architecture rules over `edges` and `node_map`."""
    t0 = time.perf_counter()
    today_str = today or datetime.date.today().isoformat()
    capabilities_by_file = capabilities_by_file or {}

    def _node_info(path: str) -> NodeArchInfo:
        if path in node_map:
            return node_map[path]
        if path.startswith("pkg:"):
            return NodeArchInfo(path=path, module="", part="", layer="external", rank=-1, role="external", tags=frozenset())
        mod = _resolve_module(path, arch.modules)
        return NodeArchInfo(
            path=path, module=mod.id if mod else "", part=mod.root if mod else ".",
            layer="", rank=None, role="source", tags=frozenset(mod.tags) if mod else frozenset(),
        )

    # Index layer groups by part/module for strict_downward / ports_in lookup
    layer_group_by_scope: dict[str, LayerGroupConfig] = {}
    for lg in arch.layers:
        if lg.part:
            layer_group_by_scope[lg.part] = lg
        if lg.module:
            layer_group_by_scope[lg.module] = lg

    pub_by_module: dict[str, PublicExportsConfig] = {p.module: p for p in arch.public_exports}
    mod_by_id: dict[str, ModuleConfig] = {m.id: m for m in arch.modules}

    raw_violations: list[ArchViolation] = []

    def _in_checked_scope(src_path: str) -> bool:
        return checked_files is None or src_path in checked_files

    # ---- Edge-level checks (ARCH001, ARCH002, ARCH003, ARCH004) ----
    for edge in edges:
        if edge.is_mock:
            continue
        if not _in_checked_scope(edge.source):
            continue
        u = _node_info(edge.source)
        v = _node_info(edge.target)
        if u.path == v.path:
            continue

        # 1. Explicit `forbid` rules (ARCH002)
        for rule in arch.forbid:
            if u.role == "test" and not rule.include_tests:
                continue
            if edge.type_only and not (arch.check_type_only or rule.include_type_only):
                continue
            forward = _matches_any_selector(u, rule.from_selectors) and _matches_any_selector(v, rule.to_selectors)
            backward = rule.bidirectional and _matches_any_selector(u, rule.to_selectors) and _matches_any_selector(v, rule.from_selectors)
            if not (forward or backward):
                continue
            if any(matches_selector(u, ef) and matches_selector(v, et) for ef, et in rule.except_pairs):
                continue
            code, num = VIOLATION_CODES["forbidden-edge"]
            targets: list[RemediationTarget] = []
            if rule.use_instead:
                for alt in rule.use_instead:
                    eps = _entrypoints_for_module(arch, alt)
                    targets.append(RemediationTarget(kind="module", module_id=alt, file=eps[0] if eps else ""))
                instead_desc = ", ".join(
                    f"'{t.module_id}' ({t.file})" if t.file else f"'{t.module_id}'" for t in targets
                )
                remediation = f"Use {instead_desc} instead of importing '{v.path}'."
            else:
                ports = _find_ports_for_layer(graph, node_map, u.part, {u.layer} if u.layer else set(), v.path)
                targets.extend(ports)
                comp = _find_composition_root(node_map, u.part)
                if ports:
                    p0 = ports[0]
                    remediation = f"Depend on abstract port '{p0.symbol}' ({p0.file}:{p0.line})" + (
                        f" and wire implementation in '{comp}'." if comp else "."
                    )
                else:
                    remediation = rule.reason or f"Remove forbidden import of '{v.path}' from '{u.path}'."
            msg = f"Forbidden dependency {u.module or u.layer or u.path} -> {v.module or v.layer or v.path} (`{edge.specifier or v.path}`)."
            raw_violations.append(ArchViolation(
                code=code, numeric_code=num, rule_id=rule.id, kind="forbidden-edge",
                source_file=u.path, target_file=v.path, line=edge.line, column=edge.column,
                end_line=edge.end_line, end_column=edge.end_column, specifier=edge.specifier or v.path,
                source_module=u.module, source_layer=u.layer, target_module=v.module, target_layer=v.layer,
                type_only=edge.type_only, message=msg, reason=rule.reason or msg,
                remediation=remediation, suggested_targets=tuple(targets),
            ))

        # Skip test files for remaining production rules
        if u.role == "test":
            continue
        if edge.type_only and not arch.check_type_only:
            continue

        # 2. Intra-part / intra-module layer rank inversion (ARCH001)
        if u.role != "composition-root" and v.role != "external" and u.rank is not None and v.rank is not None:
            same_scope = (u.part and u.part == v.part) or (u.module and u.module == v.module)
            if same_scope and u.layer != v.layer:
                lg = layer_group_by_scope.get(u.part) or layer_group_by_scope.get(u.module)
                strict_down = lg.strict_downward if lg else False
                upward = v.rank > u.rank
                skipped = strict_down and v.rank < u.rank - 1
                if upward or skipped:
                    code, num = VIOLATION_CODES["layer-inversion"]
                    rule_id = f"layer-rank:{u.layer}->{v.layer}"
                    allowed_layers = {r.id for r in (lg.ranks if lg else ()) if r.rank <= u.rank}
                    ports = _find_ports_for_layer(graph, node_map, u.part, allowed_layers, v.path)
                    comp = _find_composition_root(node_map, u.part)
                    if ports:
                        p0 = ports[0]
                        remediation = f"Depend on abstract port '{p0.symbol}' ({p0.file}:{p0.line})" + (
                            f" and inject the '{v.layer}' adapter in '{comp}'." if comp else "."
                        )
                    else:
                        remediation = (
                            f"Define an abstract port/interface in layer '{u.layer}' instead of importing "
                            f"higher layer '{v.layer}' ('{v.path}')"
                            + (f" and wire it in '{comp}'." if comp else ".")
                        )
                    reason = (
                        f"Layer '{u.layer}' (rank {u.rank}) cannot import layer '{v.layer}' (rank {v.rank})."
                        if upward else
                        f"Strict downward layer rule: '{u.layer}' (rank {u.rank}) cannot skip directly to '{v.layer}' (rank {v.rank})."
                    )
                    raw_violations.append(ArchViolation(
                        code=code, numeric_code=num, rule_id=rule_id, kind="layer-inversion",
                        source_file=u.path, target_file=v.path, line=edge.line, column=edge.column,
                        end_line=edge.end_line, end_column=edge.end_column, specifier=edge.specifier or v.path,
                        source_module=u.module, source_layer=u.layer, target_module=v.module, target_layer=v.layer,
                        type_only=edge.type_only, message=reason, reason=reason,
                        remediation=remediation, suggested_targets=tuple(ports),
                    ))

        # 3. Closed-world cross-module `allow` matrix (ARCH003)
        if u.module and v.module and u.module != v.module:
            src_mod_cfg = mod_by_id.get(u.module)
            is_closed = arch.default_policy == "closed" or (src_mod_cfg is not None and src_mod_cfg.closed)
            if is_closed:
                allowed = any(
                    _matches_any_selector(u, r.from_selectors)
                    and _matches_any_selector(v, r.to_selectors)
                    and (not r.kinds or edge.kind in r.kinds)
                    for r in arch.allow
                )
                if not allowed:
                    code, num = VIOLATION_CODES["unlisted-edge"]
                    permitted_targets = sorted({
                        t for r in arch.allow if _matches_any_selector(u, r.from_selectors) for t in r.to_selectors
                    })
                    targets = [
                        RemediationTarget(
                            kind="module", module_id=pt,
                            file=(_entrypoints_for_module(arch, pt)[0] if _entrypoints_for_module(arch, pt) else ""),
                        )
                        for pt in permitted_targets[:3]
                    ]
                    if permitted_targets:
                        remediation = (
                            f"Module '{u.module}' is only allowed to depend on: {', '.join(permitted_targets)}. "
                            f"Extract shared code into one of those modules or add an explicit `arch.allow` rule."
                        )
                    else:
                        remediation = (
                            f"Module '{u.module}' has no allowed dependency on '{v.module}' under `default_policy: closed`. "
                            f"Remove the import or add an explicit `arch.allow` rule."
                        )
                    reason = f"Cross-module dependency '{u.module}' -> '{v.module}' is not permitted by `arch.allow`."
                    raw_violations.append(ArchViolation(
                        code=code, numeric_code=num, rule_id="closed-allow-matrix", kind="unlisted-edge",
                        source_file=u.path, target_file=v.path, line=edge.line, column=edge.column,
                        end_line=edge.end_line, end_column=edge.end_column, specifier=edge.specifier or v.path,
                        source_module=u.module, source_layer=u.layer, target_module=v.module, target_layer=v.layer,
                        type_only=edge.type_only, message=reason, reason=reason,
                        remediation=remediation, suggested_targets=tuple(targets),
                    ))

        # 4. `public_exports` deep-import check (ARCH004)
        if v.module and v.module in pub_by_module:
            pub = pub_by_module[v.module]
            same_module = u.module == v.module
            if not (same_module and pub.allow_internal_within_module):
                norm_eps = {ep.replace("\\", "/").lstrip("./") for ep in pub.entrypoints}
                if norm_eps and v.path not in norm_eps:
                    code, num = VIOLATION_CODES["deep-import"]
                    primary_ep = sorted(norm_eps)[0]
                    ep_exports: tuple[str, ...] = ()
                    if graph is not None and getattr(graph, "exports", None):
                        import code_graph_search as _cgs  # type: ignore

                        for nid, exps in graph.exports.items():
                            if _cgs.module_file(graph, nid).replace("\\", "/").lstrip("./") == primary_ep:
                                ep_exports = tuple(exps[:8])
                                break
                    rt = RemediationTarget(
                        kind="entrypoint", module_id=v.module, file=primary_ep, exported_symbols=ep_exports,
                    )
                    reason = f"Deep import into internal file '{v.path}' of module '{v.module}' bypasses public_exports."
                    exports_note = f" (public exports: {', '.join(ep_exports[:5])})" if ep_exports else ""
                    remediation = (
                        f"Import from public entrypoint '{primary_ep}' of module '{v.module}'{exports_note} "
                        f"instead of internal path '{v.path}'."
                    )
                    raw_violations.append(ArchViolation(
                        code=code, numeric_code=num, rule_id=f"public-exports:{v.module}", kind="deep-import",
                        source_file=u.path, target_file=v.path, line=edge.line, column=edge.column,
                        end_line=edge.end_line, end_column=edge.end_column, specifier=edge.specifier or v.path,
                        source_module=u.module, source_layer=u.layer, target_module=v.module, target_layer=v.layer,
                        type_only=edge.type_only, message=reason, reason=reason,
                        remediation=remediation, suggested_targets=(rt,),
                    ))

    # ---- 5. Acyclicity rules (ARCH005) ----
    for ac_rule in arch.acyclic:
        proj_adj: dict[str, set[str]] = {}
        proj_edges: dict[tuple[str, str], list[GraphEdge]] = {}
        for edge in edges:
            if edge.is_mock:
                continue
            u = _node_info(edge.source)
            v = _node_info(edge.target)
            if u.role == "test" or v.role == "external":
                continue
            if ac_rule.scope == "modules":
                if not u.module or not v.module or u.module == v.module:
                    continue
                if ac_rule.targets and "*" not in ac_rule.targets:
                    if u.module not in ac_rule.targets or v.module not in ac_rule.targets:
                        continue
                pu, pv = u.module, v.module
            elif ac_rule.scope == "layers":
                if not u.layer or not v.layer or u.layer == v.layer:
                    continue
                if u.part != v.part:
                    continue
                if ac_rule.part and ac_rule.part != "*" and u.part != ac_rule.part:
                    continue
                pu, pv = f"{u.part}#{u.layer}", f"{v.part}#{v.layer}"
            else:  # files
                if ac_rule.globs:
                    if not (any(match_glob(u.path, g) for g in ac_rule.globs) and any(match_glob(v.path, g) for g in ac_rule.globs)):
                        continue
                if u.path == v.path:
                    continue
                pu, pv = u.path, v.path
            proj_adj.setdefault(pu, set()).add(pv)
            proj_edges.setdefault((pu, pv), []).append(edge)

        for scc in tarjan_scc(proj_adj):
            if len(scc) <= 1:
                continue
            scc_set = frozenset(scc)
            intra_edges: list[GraphEdge] = []
            for pu in scc:
                for pv in proj_adj.get(pu, ()):
                    if pv in scc_set:
                        intra_edges.extend(proj_edges.get((pu, pv), ()))
            # If --files is set, only emit cycle if at least one intra-SCC edge touches checked_files
            if checked_files is not None:
                touching = [e for e in intra_edges if e.source in checked_files or e.target in checked_files]
                if not touching:
                    continue
                rep_edge = touching[0]
            else:
                rep_edge = sorted(intra_edges, key=lambda e: (e.source, e.target, e.line))[0]

            cycle_path = " -> ".join([*scc, scc[0]])
            code, num = VIOLATION_CODES["cycle"]
            u = _node_info(rep_edge.source)
            v = _node_info(rep_edge.target)
            reason = f"Dependency cycle ({ac_rule.scope}) violating '{ac_rule.id}': {cycle_path}."
            remediation = (
                f"Break cycle {cycle_path} (closing edge: {rep_edge.source}:{rep_edge.line} -> {rep_edge.target}) "
                f"by extracting shared contracts into a lower-rank or shared module."
            )
            raw_violations.append(ArchViolation(
                code=code, numeric_code=num, rule_id=ac_rule.id, kind="cycle",
                source_file=rep_edge.source, target_file=rep_edge.target,
                line=rep_edge.line, column=rep_edge.column,
                end_line=rep_edge.end_line, end_column=rep_edge.end_column,
                specifier=rep_edge.specifier or rep_edge.target,
                source_module=u.module, source_layer=u.layer,
                target_module=v.module, target_layer=v.layer,
                type_only=rep_edge.type_only, message=reason, reason=reason,
                remediation=remediation,
                cycle_members=tuple(sorted(scc)),
                cycle_edge_count=len(intra_edges),
                cycle_scope=ac_rule.scope,
            ))

    # ---- 6. Capabilities check (ARCH006) ----
    if graph is not None and hasattr(graph, "arch_capabilities") and graph.arch_capabilities:
        for fpath, caps in sorted(capabilities_by_file.items()):
            if not _in_checked_scope(fpath):
                continue
            u = _node_info(fpath)
            if u.role in ("test", "composition-root"):
                continue
            part_rules = graph.arch_capabilities.get(u.part, {})
            for cap_name, cap_line, cap_evidence in caps:
                crule = part_rules.get(cap_name)
                if crule is None or not u.layer or not crule.breaks(u.layer):
                    continue
                code, num = VIOLATION_CODES["capability"]
                allowed_str = ", ".join(crule.allowed) if crule.allowed else "infrastructure/adapter layers"
                reason = f"Layer '{u.layer}' cannot use capability '{cap_name}' ({cap_evidence})."
                remediation = crule.fix or f"Move '{cap_name}' usage out of '{u.layer}' into allowed layer(s): {allowed_str}."
                raw_violations.append(ArchViolation(
                    code=code, numeric_code=num, rule_id=f"capability:{cap_name}", kind="capability",
                    source_file=u.path, target_file=cap_name, line=cap_line, column=1,
                    end_line=cap_line, end_column=1, specifier=cap_name,
                    source_module=u.module, source_layer=u.layer, target_module="", target_layer="",
                    type_only=False, message=reason, reason=reason, remediation=remediation,
                ))

    # ---- 7. Required edges (ARCH007, never baselined) ----
    outgoing_by_src: dict[str, set[str]] = {}
    for edge in edges:
        outgoing_by_src.setdefault(edge.source, set()).add(edge.target)
    for req in arch.required:
        for path, u in sorted(node_map.items()):
            if u.role == "external" or not _in_checked_scope(path):
                continue
            if not match_glob(path, req.from_pattern):
                continue
            targets_imported = outgoing_by_src.get(path, set())
            if not any(match_glob(t, req.must_import) for t in targets_imported):
                code, num = VIOLATION_CODES["missing-required"]
                reason = req.reason or f"File '{path}' must import a target matching '{req.must_import}'."
                remediation = f"Add an import matching '{req.must_import}' in '{path}'."
                raw_violations.append(ArchViolation(
                    code=code, numeric_code=num, rule_id=req.id, kind="missing-required",
                    source_file=path, target_file=req.must_import, line=1, column=1,
                    end_line=1, end_column=1, specifier=req.must_import,
                    source_module=u.module, source_layer=u.layer, target_module="", target_layer="",
                    type_only=False, message=reason, reason=reason, remediation=remediation,
                ))

    # ---- Baseline / Ratchet filtering ----
    active: list[ArchViolation] = []
    baselined_count = 0
    expired_count = 0
    matched_baseline_lines: set[str] = set()
    use_ratchet = arch.ratchet.mode != "off"

    for v in raw_violations:
        if not use_ratchet or v.kind == "missing-required":
            active.append(v)
            continue
        entry: Optional[BaselineEntry] = None
        if v.kind in ("layer-inversion", "forbidden-edge", "unlisted-edge"):
            entry = baseline.match_edge(v.source_file, v.target_file, v.rule_id)
        elif v.kind == "deep-import":
            entry = baseline.match_deep_import(v.source_file, v.target_file)
        elif v.kind == "cycle":
            c_entry, covered = baseline.match_cycle(v.rule_id, v.cycle_scope, frozenset(v.cycle_members), v.cycle_edge_count)
            entry = c_entry if covered else None
        elif v.kind == "capability":
            entry = baseline.match_capability(v.source_file, v.specifier)

        if entry is not None:
            matched_baseline_lines.add(entry.raw_line)
            if arch.ratchet.fail_on_expired and entry.terms.expired(today_str):
                expired_count += 1
                active.append(ArchViolation(
                    code=v.code, numeric_code=v.numeric_code, rule_id=v.rule_id, kind=v.kind,
                    source_file=v.source_file, target_file=v.target_file,
                    line=v.line, column=v.column, end_line=v.end_line, end_column=v.end_column,
                    specifier=v.specifier, source_module=v.source_module, source_layer=v.source_layer,
                    target_module=v.target_module, target_layer=v.target_layer,
                    type_only=v.type_only, message=f"[expired {entry.terms.expires}] {v.message}",
                    reason=v.reason, remediation=v.remediation,
                    suggested_targets=v.suggested_targets, expired=True,
                ))
            else:
                baselined_count += 1
        else:
            active.append(v)

    # Stale baseline detection (only meaningful on full check, or for entries whose source is in checked_files)
    stale_entries: list[str] = []
    if use_ratchet:
        for entry in baseline.entries:
            if entry.raw_line in matched_baseline_lines:
                continue
            if checked_files is not None:
                if entry.kind in ("baseline", "baseline-deep-import", "baseline-capability") and len(entry.key) >= 2:
                    if entry.key[1] not in checked_files:
                        continue
                else:
                    continue
            stale_entries.append(entry.raw_line)

    # Sort deterministically
    active.sort(key=lambda v: (v.source_file, v.line, v.code, v.rule_id, v.target_file))
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    if active:
        status = "fail"
        exit_code = 1
    elif strict and arch.ratchet.mode == "strict-shrink" and stale_entries:
        status = "strict-fail"
        exit_code = 2
    else:
        status = "pass"
        exit_code = 0

    return ArchCheckResult(
        status=status,
        workspace_root=os.path.abspath(root),
        checked_files=tuple(sorted(checked_files)) if checked_files is not None else (),
        violations=tuple(active),
        baselined_count=baselined_count,
        expired_count=expired_count,
        stale_baseline_count=len(stale_entries),
        elapsed_ms=elapsed_ms,
        exit_code=exit_code,
        stale_entries=tuple(stale_entries),
    )


# ---------------------------------------------------------------------------
# Graph loading & high-level `check_arch`
# ---------------------------------------------------------------------------

def _load_code_graph(root: str) -> tuple[Optional[Any], str]:
    import code_graph_search as _cgs  # type: ignore

    index_path = os.path.join(root, ".wingbox", "index.sexp")
    if not os.path.isfile(index_path):
        return None, f"missing code graph {index_path}: run `wingbox build` first"
    graph = _cgs.CodeGraph()
    loaded = graph.load(index_path, root)
    if isinstance(loaded, _cgs.MapLoadErr):
        return None, loaded.error
    return graph, ""


def _edges_from_graph(graph: Any) -> tuple[list[str], list[GraphEdge], dict[str, list[tuple[str, int, str]]]]:
    import code_graph_search as _cgs  # type: ignore

    nid_to_file: dict[str, str] = {}
    for nid in graph.nodes:
        nid_to_file[nid] = _cgs.module_file(graph, nid).replace("\\", "/").lstrip("./")

    edges: list[GraphEdge] = []
    for e in graph.all_edges:
        if e.etype not in ("imports", "data-flow"):
            continue
        src = nid_to_file.get(e.source, e.source).replace("\\", "/").lstrip("./")
        tgt = nid_to_file.get(e.target, e.target).replace("\\", "/").lstrip("./")
        line = e.lines[0] if e.lines else 1
        type_only = ":type-only" in e.flags
        is_mock = ":mock" in e.flags
        ekind = "type" if type_only else ("re-export" if ":re-export" in e.flags else "import")
        edges.append(GraphEdge(
            source=src, target=tgt, line=line, column=1, end_line=line, end_column=1,
            specifier=tgt, kind=ekind, type_only=type_only, is_mock=is_mock,
        ))

    caps: dict[str, list[tuple[str, int, str]]] = {}
    for nid, clist in getattr(graph, "capabilities", {}).items():
        fpath = nid_to_file.get(nid, nid)
        caps[fpath] = [(c.capability, c.line, c.evidence) for c in clist]

    return sorted(set(nid_to_file.values())), edges, caps


def _git_diff_files(root: str, diff_ref: str) -> list[str]:
    """Return repo-relative modified/untracked files against `diff_ref`."""
    files: set[str] = set()
    try:
        proc = subprocess.run(
            ["git", "-C", root, "diff", "--name-only", diff_ref],
            capture_output=True, text=True, check=False, timeout=15,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if line.strip():
                    files.add(line.strip().replace("\\", "/"))
        untracked = subprocess.run(
            ["git", "-C", root, "ls-files", "--others", "--exclude-standard"],
            capture_output=True, text=True, check=False, timeout=15,
        )
        if untracked.returncode == 0:
            for line in untracked.stdout.splitlines():
                if line.strip():
                    files.add(line.strip().replace("\\", "/"))
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted(files)


def check_arch(
    root: str,
    *,
    files: Optional[Sequence[str]] = None,
    diff_ref: Optional[str] = None,
    strict: bool = False,
    today: Optional[str] = None,
    arch_config: Optional[ArchConfig] = None,
) -> ArchCheckResult:
    """Run formal architecture verification on `root` (full or `--files` / `--diff` overlay)."""
    t0 = time.perf_counter()
    abs_root = os.path.abspath(root)
    graph, graph_err = _load_code_graph(abs_root)
    if graph is None:
        return ArchCheckResult(
            status="error", workspace_root=abs_root, checked_files=(), violations=(),
            baselined_count=0, expired_count=0, stale_baseline_count=0,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            exit_code=3, error=graph_err,
        )

    library = load_library()
    arch = arch_config
    if arch is None:
        cfg_path = os.path.join(abs_root, CONFIG_FILE)
        if not os.path.isfile(cfg_path):
            return ArchCheckResult(
                status="error", workspace_root=abs_root, checked_files=(), violations=(),
                baselined_count=0, expired_count=0, stale_baseline_count=0,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                exit_code=3, error=f"missing {CONFIG_FILE}: run `wingbox arch init --ratchet` first",
            )
        parsed = parse_config(Path(cfg_path).read_text(encoding="utf-8"), library)
        if isinstance(parsed, ConfigErr):
            return ArchCheckResult(
                status="error", workspace_root=abs_root, checked_files=(), violations=(),
                baselined_count=0, expired_count=0, stale_baseline_count=0,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                exit_code=3, error=parsed.error,
            )
        arch = parsed.arch or ArchConfig()

    file_list, edges, caps = _edges_from_graph(graph)
    known_files = set(file_list)

    # Resolve target checked_files from --files and/or --diff
    checked_set: Optional[set[str]] = None
    overlay_files: list[str] = []
    if files is not None or diff_ref is not None:
        checked_set = set()
        if files:
            for f in files:
                rel = os.path.relpath(os.path.abspath(os.path.join(abs_root, f)), abs_root).replace(os.sep, "/")
                checked_set.add(rel)
                overlay_files.append(rel)
        if diff_ref is not None:
            for f in _git_diff_files(abs_root, diff_ref):
                checked_set.add(f)
                if f not in overlay_files:
                    overlay_files.append(f)

    # Apply fast in-memory overlay for touched files on disk
    if overlay_files:
        ws_packages = _discover_workspace_packages(abs_root)
        overlay_set = set(overlay_files)
        known_files.update(overlay_set)
        edges = [e for e in edges if e.source not in overlay_set]
        for rel in overlay_files:
            edges.extend(extract_overlay_edges(abs_root, rel, known_files, ws_packages))
            full_p = os.path.join(abs_root, rel)
            if os.path.isfile(full_p):
                try:
                    content = Path(full_p).read_text(encoding="utf-8", errors="replace")
                    found_caps = scan_capabilities(rel, content)
                    caps[rel] = [(c.capability, c.line, c.evidence) for c in found_caps]
                except OSError:
                    pass

    # Load baseline
    baseline_path = os.path.join(abs_root, arch.ratchet.baseline_file)
    if os.path.isfile(baseline_path):
        baseline = parse_baseline_sexp(Path(baseline_path).read_text(encoding="utf-8"))
    else:
        baseline = BaselineStore()

    all_paths = sorted(known_files | {e.source for e in edges} | {e.target for e in edges})
    node_map = build_node_arch_map(all_paths, arch, graph=graph)
    return evaluate_arch(
        abs_root, arch, node_map, edges, baseline,
        checked_files=checked_set, strict=strict, today=today,
        graph=graph, capabilities_by_file=caps,
    )


# ---------------------------------------------------------------------------
# Auto-inference and ratchet onboarding (`wingbox arch init --ratchet`)
# ---------------------------------------------------------------------------

def _infer_modules(root: str, file_paths: Sequence[str]) -> tuple[ModuleConfig, ...]:
    """Stage 1: Discover workspace packages or top-level feature/module slices."""
    root_path = Path(root)
    discovered: dict[str, tuple[str, list[str]]] = {}  # id -> (root_rel, tags)

    # 1. Explicit workspace package folders with manifests
    manifest_names = ("package.json", "Cargo.toml", "go.mod", "pyproject.toml")
    container_dirs = ("packages", "apps", "applications", "services", "libs", "crates", "modules")
    for cdir in container_dirs:
        base = root_path / cdir
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            rel = f"{cdir}/{child.name}"
            has_manifest = any((child / m).is_file() for m in manifest_names)
            child_files = [p for p in file_paths if p.startswith(rel + "/")]
            if has_manifest or len(child_files) >= 1:
                mid = child.name
                if mid in discovered:
                    mid = f"{cdir}-{child.name}"
                tier = "tier:shared" if child.name in _SHARED_MODULE_NAMES else (
                    "tier:service" if cdir in ("apps", "applications", "services") else "tier:package"
                )
                discovered[mid] = (rel, [tier, f"scope:{child.name}"])

    # 2. Single-package fallback: top-level subfolders under src/ or root with >= 2 source files
    if not discovered:
        groups: dict[str, list[str]] = {}
        for p in file_paths:
            parts = p.split("/")
            if len(parts) >= 3 and parts[0] == "src":
                key = f"src/{parts[1]}"
                groups.setdefault(key, []).append(p)
            elif len(parts) >= 2 and parts[0] not in ("tests", "__tests__", "scripts", "docs"):
                key = parts[0]
                groups.setdefault(key, []).append(p)
        for folder, members in sorted(groups.items()):
            if len(members) >= 2:
                mid = folder.split("/")[-1]
                if mid not in discovered:
                    tier = "tier:shared" if mid in _SHARED_MODULE_NAMES else "tier:module"
                    discovered[mid] = (folder, [tier, f"scope:{mid}"])

    modules = [
        ModuleConfig(
            id=mid,
            root=mroot,
            globs=(f"{mroot}/**",),
            tags=tuple(tags),
        )
        for mid, (mroot, tags) in sorted(discovered.items())
    ]
    return tuple(modules)


def _infer_public_exports(
    root: str,
    modules: Sequence[ModuleConfig],
    file_paths: Sequence[str],
    edges: Sequence[GraphEdge],
    node_map: Mapping[str, NodeArchInfo],
) -> tuple[PublicExportsConfig, ...]:
    """Stage 2: Discover canonical barrels / manifest entrypoints for each module."""
    file_set = set(file_paths)
    root_path = Path(root)
    pubs: list[PublicExportsConfig] = []

    for mod in modules:
        eps: list[str] = []
        # Check package.json main/exports/source/types
        pj = root_path / mod.root / "package.json"
        if pj.is_file():
            try:
                data = json.loads(pj.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in ("source", "main", "module", "types"):
                        val = data.get(key)
                        if isinstance(val, str) and val.strip():
                            cand = os.path.normpath(os.path.join(mod.root, val)).replace(os.sep, "/").lstrip("./")
                            if cand in file_set and cand not in eps:
                                eps.append(cand)
            except (OSError, ValueError):
                pass
        # Check canonical barrels
        for barrel in _BARREL_NAMES:
            cand = f"{mod.root}/{barrel}".lstrip("./")
            if cand in file_set and cand not in eps:
                eps.append(cand)
        if not eps:
            continue

        # Check ratio of cross-module incoming edges targeting entrypoints
        ep_set = set(eps)
        incoming = [
            e for e in edges
            if not e.is_mock
            and node_map.get(e.target) is not None
            and node_map[e.target].module == mod.id
            and node_map.get(e.source) is not None
            and node_map[e.source].module != mod.id
            and node_map[e.source].role != "test"
        ]
        if incoming:
            on_ep = sum(1 for e in incoming if e.target in ep_set)
            if on_ep / len(incoming) < 0.70:
                continue

        pubs.append(PublicExportsConfig(
            module=mod.id,
            entrypoints=tuple(sorted(eps)),
            auto_from_manifest=True,
            allow_internal_within_module=True,
        ))
    return tuple(pubs)


def _infer_layers(root: str, file_paths: Sequence[str], graph: Any) -> tuple[LayerGroupConfig, ...]:
    """Stage 3: Build formal LayerGroupConfig from graph arch_ranks / detected styles."""
    groups: list[LayerGroupConfig] = []
    if graph is not None and getattr(graph, "arch_ranks", None):
        import code_graph_search as _cgs  # type: ignore

        for part, ranks in sorted(graph.arch_ranks.items()):
            if not ranks:
                continue
            # Collect folders per layer from graph.labels
            folders_by_layer: dict[str, set[str]] = {}
            for nid, lbl in graph.labels.items():
                if lbl.part != part or not lbl.layer or lbl.layer not in ranks:
                    continue
                fpath = _cgs.module_file(graph, nid).replace("\\", "/").lstrip("./")
                rel = fpath[len(part) + 1:] if part not in ("", ".") and fpath.startswith(part + "/") else fpath
                parent = os.path.dirname(rel)
                if parent:
                    folders_by_layer.setdefault(lbl.layer, set()).add(f"{parent}/**")
            rank_cfgs = tuple(
                LayerRankConfig(
                    id=layer_id,
                    rank=rank_num,
                    paths=tuple(sorted(folders_by_layer.get(layer_id, ()))),
                )
                for layer_id, rank_num in sorted(ranks.items(), key=lambda kv: (kv[1], kv[0]))
            )
            groups.append(LayerGroupConfig(
                part=part,
                strict_downward=False,
                ranks=rank_cfgs,
            ))
    return tuple(groups)


def init_arch_ratchet(
    root: str,
    *,
    ratchet: bool = True,
    policy: str = "auto",
    force: bool = False,
    dry_run: bool = False,
    today: Optional[str] = None,
) -> ArchInitResult:
    """Zero-config ratchet onboarding: infer `arch:` rules and grandfather legacy debt."""
    abs_root = os.path.abspath(root)
    today_str = today or datetime.date.today().isoformat()
    cfg_path = os.path.join(abs_root, CONFIG_FILE)
    baseline_path = os.path.join(abs_root, BASELINE_FILE)

    graph, graph_err = _load_code_graph(abs_root)
    if graph is None:
        return ArchInitResult(
            status="error", workspace_root=abs_root, config_path=cfg_path, baseline_path=baseline_path,
            modules_count=0, layers_count=0, allow_rules_count=0, public_exports_count=0,
            baselined_count=0, active_violations_after=0, dry_run=dry_run, error=graph_err,
        )

    library = load_library()
    existing_config: Optional[ConfigOk] = None
    if os.path.isfile(cfg_path):
        parsed = parse_config(Path(cfg_path).read_text(encoding="utf-8"), library)
        if isinstance(parsed, ConfigOk):
            existing_config = parsed
            if parsed.arch is not None and not force:
                return ArchInitResult(
                    status="error", workspace_root=abs_root, config_path=cfg_path, baseline_path=baseline_path,
                    modules_count=0, layers_count=0, allow_rules_count=0, public_exports_count=0,
                    baselined_count=0, active_violations_after=0, dry_run=dry_run,
                    error=f"{CONFIG_FILE} already has an `arch:` section; pass --force to overwrite",
                )

    file_list, edges, caps = _edges_from_graph(graph)

    # Stage 1: Modules
    modules = _infer_modules(abs_root, file_list)

    # Preliminary node map for stages 2-4
    prelim_arch = ArchConfig(modules=modules, tests=DEFAULT_TEST_GLOBS)
    prelim_nodes = build_node_arch_map(file_list, prelim_arch, graph=graph)

    # Stage 2: Public entrypoints
    public_exports = _infer_public_exports(abs_root, modules, file_list, edges, prelim_nodes)

    # Stage 3: Intra-part layers
    layers = _infer_layers(abs_root, file_list, graph)

    # Stage 4: Cross-module closed allow matrix & acyclicity
    if policy == "auto":
        default_policy = "closed" if len(modules) >= 2 else "open"
    else:
        default_policy = policy

    mod_adj: dict[str, set[str]] = {}
    for edge in edges:
        if edge.is_mock:
            continue
        u = prelim_nodes.get(edge.source)
        v = prelim_nodes.get(edge.target)
        if u is None or v is None or u.role == "test" or v.role == "external":
            continue
        if u.module and v.module and u.module != v.module:
            mod_adj.setdefault(u.module, set()).add(v.module)

    # Identify cyclic module pairs so cycles are ratcheted rather than allowed freely
    cyclic_modules: set[str] = set()
    for scc in tarjan_scc(mod_adj):
        if len(scc) > 1:
            cyclic_modules.update(scc)

    allow_rules: list[AllowRuleConfig] = []
    for src_mod in sorted(mod_adj):
        non_cyclic_targets = sorted(
            tgt for tgt in mod_adj[src_mod]
            if not (src_mod in cyclic_modules and tgt in cyclic_modules)
        )
        if non_cyclic_targets:
            allow_rules.append(AllowRuleConfig(
                id=f"allow-{src_mod}",
                from_selectors=(src_mod,),
                to_selectors=tuple(non_cyclic_targets),
            ))

    acyclic_rules: list[AcyclicRuleConfig] = []
    if len(modules) >= 2:
        acyclic_rules.append(AcyclicRuleConfig(id="acyclic-workspace-modules", scope="modules", targets=("*",)))
    if layers:
        acyclic_rules.append(AcyclicRuleConfig(id="acyclic-part-layers", scope="layers", part="*"))

    ratchet_cfg = RatchetConfig(
        baseline_file=BASELINE_FILE,
        mode="strict-shrink" if ratchet else "off",
        fail_on_expired=True,
        auto_prune_on_update=True,
        require_reason_on_add=True,
    )

    arch = ArchConfig(
        default_policy=default_policy,
        check_type_only=True,
        tests=DEFAULT_TEST_GLOBS,
        modules=modules,
        layers=layers,
        allow=tuple(allow_rules),
        forbid=(),
        acyclic=tuple(acyclic_rules),
        public_exports=public_exports,
        required=(),
        ratchet=ratchet_cfg,
    )

    # Stage 5: Evaluate against empty baseline to extract legacy debt
    node_map = build_node_arch_map(file_list, arch, graph=graph)
    initial_check = evaluate_arch(
        abs_root, arch, node_map, edges, BaselineStore(),
        strict=False, today=today_str, graph=graph, capabilities_by_file=caps,
    )

    baseline_text = render_baseline_sexp(initial_check.violations, today_str) if ratchet else ""
    baseline_store = parse_baseline_sexp(baseline_text) if ratchet else BaselineStore()

    # Stage 6: Self-verify against generated baseline
    verified = evaluate_arch(
        abs_root, arch, node_map, edges, baseline_store,
        strict=False, today=today_str, graph=graph, capabilities_by_file=caps,
    )

    if not dry_run:
        os.makedirs(os.path.join(abs_root, ".wingbox"), exist_ok=True)
        # Render config preserving existing parts if any
        if existing_config is not None:
            from .config import plan_from_config
            paths = list_files(abs_root, frozenset({".git", ".wingbox", "node_modules", "__pycache__"}), frozenset())
            plan = plan_from_config(existing_config, paths, text_reader(abs_root), library)
            cfg_text = render_config(plan, library, today_str, paths=paths, arch=arch)
        else:
            paths = list_files(abs_root, frozenset({".git", ".wingbox", "node_modules", "__pycache__"}), frozenset())
            plan = detect_plan(paths, text_reader(abs_root), library)
            cfg_text = render_config(plan, library, today_str, paths=paths, arch=arch)
        Path(cfg_path).write_text(cfg_text, encoding="utf-8", newline="\n")
        if ratchet:
            Path(baseline_path).write_text(baseline_text, encoding="utf-8", newline="\n")

    return ArchInitResult(
        status="ok",
        workspace_root=abs_root,
        config_path=cfg_path,
        baseline_path=baseline_path,
        modules_count=len(modules),
        layers_count=sum(len(g.ranks) for g in layers),
        allow_rules_count=len(allow_rules),
        public_exports_count=len(public_exports),
        baselined_count=len(baseline_store.entries),
        active_violations_after=len(verified.violations),
        dry_run=dry_run,
        arch=arch,
    )


def shrink_baseline(root: str, *, today: Optional[str] = None) -> tuple[int, str]:
    """Remove resolved stale entries from `.wingbox/baseline.sexp`; refuse if active violations exist."""
    abs_root = os.path.abspath(root)
    result = check_arch(abs_root, strict=False, today=today)
    if result.exit_code == 3:
        return 3, result.error
    if result.violations:
        return 1, f"cannot shrink baseline: {len(result.violations)} active violation(s) remain"
    baseline_path = os.path.join(abs_root, BASELINE_FILE)
    if not os.path.isfile(baseline_path):
        return 0, "no baseline file to shrink"
    stale_set = set(result.stale_entries)
    if not stale_set:
        return 0, "baseline is already minimal (0 stale entries)"
    kept_lines = [
        line for line in Path(baseline_path).read_text(encoding="utf-8").splitlines()
        if line.strip() not in stale_set
    ]
    Path(baseline_path).write_text("\n".join(kept_lines) + "\n", encoding="utf-8", newline="\n")
    return 0, f"removed {len(stale_set)} resolved baseline entry(ies) from {BASELINE_FILE}"


# ---------------------------------------------------------------------------
# Output formatters (json, sexp, human)
# ---------------------------------------------------------------------------

def format_arch_check_json(result: ArchCheckResult) -> str:
    payload: dict[str, Any] = {
        "status": result.status,
        "workspaceRoot": result.workspace_root,
        "checkedFiles": list(result.checked_files),
        "counts": {
            "active": len(result.violations),
            "baselined": result.baselined_count,
            "expired": result.expired_count,
            "staleBaseline": result.stale_baseline_count,
        },
        "elapsedMs": result.elapsed_ms,
        "violations": [v.to_dict() for v in result.violations],
    }
    if result.error:
        payload["error"] = result.error
    return json.dumps(payload, indent=2)


def format_arch_check_sexp(result: ArchCheckResult) -> str:
    if result.error:
        return f"(arch-check :status error :error {q(result.error)})"
    checked = " ".join(q(f) for f in result.checked_files)
    lines = [
        f"(arch-check :status {result.status} :checked-files ({checked}) "
        f":active {len(result.violations)} :baselined {result.baselined_count} "
        f":expired {result.expired_count} :stale-baseline {result.stale_baseline_count} "
        f":elapsed-ms {result.elapsed_ms})"
    ]
    for v in result.violations:
        lines.append(
            f"(arch-violation {v.code} {q(v.source_file)} {q(v.target_file)} "
            f":rule {q(v.rule_id)} :kind {v.kind} :line {v.line} :col {v.column} "
            f":src-module {q(v.source_module)} :src-layer {q(v.source_layer or '-')} "
            f":tgt-module {q(v.target_module)} :tgt-layer {q(v.target_layer or '-')} "
            f":specifier {q(v.specifier)} :reason {q(v.reason)} :remediation {q(v.remediation)})"
        )
    return "\n".join(lines)


def format_arch_check_human(result: ArchCheckResult) -> str:
    if result.error:
        return f"[wingbox arch] ERROR: {result.error}"
    if not result.violations:
        if result.status == "strict-fail":
            return (
                f"[wingbox arch] STRICT FAIL: 0 active violations, but {result.stale_baseline_count} "
                f"stale baseline entry(ies) remain. Run `wingbox arch ratchet --shrink`."
            )
        scope = ", ".join(result.checked_files) if result.checked_files else "workspace"
        return (
            f"[wingbox arch] PASS ({scope}): 0 active violations, "
            f"{result.baselined_count} baselined ({result.elapsed_ms}ms)"
        )
    lines = [
        f"[wingbox arch] FAIL ({len(result.violations)} active, {result.baselined_count} baselined, {result.elapsed_ms}ms)"
    ]
    for v in result.violations:
        lines.append(f"- {v.source_file}:{v.line}:{v.column} {v.code} [{v.rule_id}]: {v.message}")
        lines.append(f"  Remediation: {v.remediation}")
    return "\n".join(lines)


def format_arch_init_json(result: ArchInitResult) -> str:
    payload: dict[str, Any] = {
        "status": result.status,
        "workspaceRoot": result.workspace_root,
        "configPath": result.config_path,
        "baselinePath": result.baseline_path,
        "modules": result.modules_count,
        "layers": result.layers_count,
        "allowRules": result.allow_rules_count,
        "publicExports": result.public_exports_count,
        "baselined": result.baselined_count,
        "activeViolationsAfter": result.active_violations_after,
        "dryRun": result.dry_run,
    }
    if result.error:
        payload["error"] = result.error
    return json.dumps(payload, indent=2)


def format_arch_init_sexp(result: ArchInitResult) -> str:
    if result.error:
        return f"(arch-init :status error :error {q(result.error)})"
    return (
        f"(arch-init :status ok :modules {result.modules_count} :layers {result.layers_count} "
        f":allow {result.allow_rules_count} :public-exports {result.public_exports_count} "
        f":baselined {result.baselined_count} :active-after {result.active_violations_after} "
        f":dry-run {'true' if result.dry_run else 'false'})"
    )


def format_arch_init_human(result: ArchInitResult) -> str:
    if result.error:
        return f"[wingbox arch init] ERROR: {result.error}"
    verb = "Would write" if result.dry_run else "Wrote"
    return (
        f"[wingbox arch init] {verb} {CONFIG_FILE} "
        f"({result.modules_count} modules, {result.layers_count} layers, "
        f"{result.allow_rules_count} allow rules, {result.public_exports_count} public_exports) "
        f"and {BASELINE_FILE} ({result.baselined_count} baselined, {result.active_violations_after} active)."
    )
