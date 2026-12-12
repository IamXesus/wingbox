"""Unit tests for wingbox core graph and parser gap fixes (Phase A/B core)."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import build_code_graph as builder
from scripts import code_graph_search as search


class LazyGrammarLoadingTest(unittest.TestCase):
    def test_importing_parsers_does_not_eagerly_load_tree_sitter(self) -> None:
        code = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
            "import build_code_graph, code_graph_search, graph_update\n"
            "import lang.go.parser, lang.typescript.parser, lang.rust.parser\n"
            "import lang.java.parser, lang.php.parser, lang.cpp.parser\n"
            "import lang.csharp.parser, lang.ruby.parser, lang.dart.parser\n"
            "loaded = sorted(m for m in sys.modules if 'tree_sitter' in m)\n"
            "assert loaded == [], f'eagerly loaded: {loaded}'\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)

    def test_parsing_typescript_loads_only_typescript_grammar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ts_file = Path(tmp) / "sample.ts"
            ts_file.write_text("export interface Port { run(): void; }\n", encoding="utf-8")
            code = (
                "import sys\n"
                f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
                "from lang.typescript.parser import parse_typescript_treesitter\n"
                f"res = parse_typescript_treesitter({str(ts_file)!r}, 'export interface Port {{ run(): void; }}\\n', 'repo', 0.0)\n"
                "assert 'Port' in res.exported_names\n"
                "loaded = sorted(m for m in sys.modules if m.startswith('tree_sitter_'))\n"
                "assert loaded == ['tree_sitter_typescript', 'tree_sitter_typescript._binding'], loaded\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)


class ExportPersistenceSchemaTest(unittest.TestCase):
    def test_schema_v2_persists_and_loads_export_and_abstract_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "src" / "domain").mkdir(parents=True)
            (repo / "src" / "infra").mkdir(parents=True)
            (repo / "src" / "domain" / "port.ts").write_text(
                "export interface JobPublisher { publish(id: string): void; }\n"
                "export function validateJob(id: string): boolean { return id.length > 0; }\n",
                encoding="utf-8",
            )
            (repo / "src" / "infra" / "rmq.ts").write_text(
                "import { JobPublisher } from '../domain/port';\n"
                "export class RabbitMqPublisher implements JobPublisher {\n"
                "  publish(id: string): void {}\n"
                "}\n",
                encoding="utf-8",
            )

            exit_code = builder.main(["--root", str(repo)])
            self.assertEqual(0, exit_code)

            index_path = repo / ".wingbox" / "index.sexp"
            content = index_path.read_text(encoding="utf-8")
            self.assertIn("(code-graph :schema 2 ", content)
            self.assertIn("(export ", content)
            self.assertIn(":abstract (JobPublisher)", content)

            g = search.CodeGraph()
            result = g.load(str(index_path), root=str(repo))
            self.assertIsInstance(result, search.MapLoadOk)
            self.assertIn("JobPublisher", g.exports.get("src/domain/port", ()))
            self.assertIn("validateJob", g.exports.get("src/domain/port", ()))
            self.assertIn("JobPublisher", g.abstract_exports.get("src/domain/port", ()))

            ports = search.find_permitted_ports(g, "src/domain/port", "src/infra/rmq")
            self.assertTrue(
                any(mod == "src/domain/port" and port == "JobPublisher" for mod, port in ports),
                ports,
            )

    def test_reader_remains_backward_compatible_with_schema_v1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index_path = Path(tmp) / "index.sexp"
            index_path.write_text(
                "(code-graph :schema 1 :files 2 :nodes 2 :edges 1 :violations 0)\n"
                "(paths\n"
                "  (src\n"
                "    (m0 a)\n"
                "    (m1 b)\n"
                "  )\n"
                ")\n"
                '(node m0 ts "module a" :naming camelCase :pkg demo)\n'
                '(node m1 ts "module b" :naming camelCase :pkg demo)\n'
                "(imports m0 m1 :line 4)\n",
                encoding="utf-8",
            )
            g = search.CodeGraph()
            result = g.load(str(index_path), root=tmp)
            self.assertIsInstance(result, search.MapLoadOk)
            self.assertEqual({"src/a", "src/b"}, set(g.nodes.keys()))
            self.assertEqual({}, g.exports)


class BoundaryLinesPreservationTest(unittest.TestCase):
    def _graph_with_boundary_violation(self, tmp: str) -> search.CodeGraph:
        index_path = Path(tmp) / "index.sexp"
        index_path.write_text(
            "(code-graph :schema 2 :files 2 :nodes 2 :edges 1 :violations 0)\n"
            "(paths\n"
            "  (src\n"
            "    (domain\n"
            "      (m0 order)\n"
            "    )\n"
            "    (infra\n"
            "      (m1 db)\n"
            "    )\n"
            "  )\n"
            ")\n"
            '(node m0 ts "order entity" :naming camelCase :pkg demo)\n'
            '(node m1 ts "database client" :naming camelCase :pkg demo)\n'
            "(imports m0 m1 :line 12)\n"
            '(arch-part "." :style layered)\n'
            '(arch-deny "." domain infra "domain imports infra")\n'
            '(layer m0 domain :part "." :style layered :rule "folder:domain" :match folder)\n'
            '(layer m1 infra :part "." :style layered :rule "folder:infra" :match folder)\n',
            encoding="utf-8",
        )
        g = search.CodeGraph()
        res = g.load(str(index_path), root=tmp)
        self.assertIsInstance(res, search.MapLoadOk)
        return g

    def test_boundary_break_preserves_lines_and_cmd_boundaries_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            g = self._graph_with_boundary_violation(tmp)
            breaks = search.boundary_violations(g, set(g.nodes.keys()))
            self.assertEqual(1, len(breaks))
            self.assertEqual((12,), breaks[0].lines)

            buf_default = io.StringIO()
            with contextlib.redirect_stdout(buf_default):
                rc_default = search.cmd_boundaries(g, "all", lines=False)
            self.assertEqual(1, rc_default)
            self.assertNotIn(":line 12", buf_default.getvalue())

            buf_lines = io.StringIO()
            with contextlib.redirect_stdout(buf_lines):
                rc_lines = search.cmd_boundaries(g, "all", lines=True)
            self.assertEqual(1, rc_lines)
            self.assertIn(":line 12", buf_lines.getvalue())


class FormalArchEvaluatorsTest(unittest.TestCase):
    def _monorepo_graph(self, tmp: str) -> search.CodeGraph:
        index_path = Path(tmp) / "index.sexp"
        index_path.write_text(
            "(code-graph :schema 2 :files 6 :nodes 6 :edges 6 :violations 0)\n"
            "(paths\n"
            "  (packages\n"
            "    (api\n"
            "      (src\n"
            "        (m0 ctrl)\n"
            "      )\n"
            "    )\n"
            "    (worker\n"
            "      (src\n"
            "        (m1 job)\n"
            "      )\n"
            "    )\n"
            "    (shared\n"
            "      (src\n"
            "        (m2 index)\n"
            "        (internal\n"
            "          (m3 hash)\n"
            "        )\n"
            "      )\n"
            "    )\n"
            "    (billing\n"
            "      (src\n"
            "        (m4 invoice)\n"
            "      )\n"
            "    )\n"
            "    (ledger\n"
            "      (src\n"
            "        (m5 entry)\n"
            "      )\n"
            "    )\n"
            "  )\n"
            ")\n"
            '(node m0 ts "api controller" :naming camelCase :pkg repo)\n'
            '(node m1 ts "worker job" :naming camelCase :pkg repo)\n'
            '(node m2 ts "shared facade" :naming camelCase :pkg repo)\n'
            '(node m3 ts "shared internal hash" :naming camelCase :pkg repo)\n'
            '(node m4 ts "billing invoice" :naming camelCase :pkg repo)\n'
            '(node m5 ts "ledger entry" :naming camelCase :pkg repo)\n'
            "(export m2 (PublicUtil normalizeUrl))\n"
            "(export m3 (normalizeUrl secretHash))\n"
            "(imports m0 m1 :line 3)\n"
            "(imports m0 m2 :line 4 (:use PublicUtil))\n"
            "(imports m0 m3 :line 5 (:use normalizeUrl))\n"
            "(imports m1 m2 :line 2)\n"
            "(imports m4 m5 :line 7)\n"
            "(imports m5 m4 :line 9)\n"
            '(arch-part "packages/api" :style layered)\n'
            '(arch-part "packages/worker" :style layered)\n'
            '(arch-part "packages/shared" :style layered)\n'
            '(arch-part "packages/billing" :style layered)\n'
            '(arch-part "packages/ledger" :style layered)\n'
            '(layer m0 api :part "packages/api" :style layered :rule "folder" :match folder)\n'
            '(layer m1 service :part "packages/worker" :style layered :rule "folder" :match folder)\n'
            '(layer m2 shared :part "packages/shared" :style layered :rule "folder" :match folder)\n'
            '(layer m3 shared :part "packages/shared" :style layered :rule "folder" :match folder)\n'
            '(layer m4 domain :part "packages/billing" :style layered :rule "folder" :match folder)\n'
            '(layer m5 domain :part "packages/ledger" :style layered :rule "folder" :match folder)\n',
            encoding="utf-8",
        )
        g = search.CodeGraph()
        res = g.load(str(index_path), root=tmp)
        self.assertIsInstance(res, search.MapLoadOk)
        return g

    def test_cross_part_forbid_and_closed_allow_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            g = self._monorepo_graph(tmp)
            forbid = (
                search.CrossPartRule(
                    rule_id="no-api-to-worker",
                    from_parts=("packages/api",),
                    to_parts=("packages/worker",),
                    bidirectional=True,
                    reason="Services must communicate via shared models",
                    use_instead=("packages/shared",),
                ),
            )
            allow = (
                search.CrossPartRule(
                    rule_id="allow-to-shared",
                    from_parts=("packages/api", "packages/worker"),
                    to_parts=("packages/shared",),
                ),
            )
            breaks = search.cross_part_violations(
                g,
                {"packages/api/src/ctrl", "packages/worker/src/job"},
                forbid_rules=forbid,
                allow_rules=allow,
                default_policy="closed",
            )
            codes = {(b.code, b.source_part, b.target_part, b.lines) for b in breaks}
            self.assertIn(("ARCH002", "packages/api", "packages/worker", (3,)), codes)
            self.assertIn(("ARCH003", "packages/api", "packages/worker", (3,)), codes)
            # Allowed api -> shared and worker -> shared must not fail
            self.assertFalse(any(b.target_part == "packages/shared" for b in breaks))

    def test_public_exports_deep_import_with_remediation_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            g = self._monorepo_graph(tmp)
            breaks = search.public_export_violations(
                g,
                set(g.nodes.keys()),
                public_exports={"packages/shared": ("packages/shared/src/index",)},
            )
            self.assertEqual(1, len(breaks))
            b = breaks[0]
            self.assertEqual("ARCH004", b.code)
            self.assertEqual("packages/api/src/ctrl", b.source)
            self.assertEqual("packages/shared/src/internal/hash", b.target)
            self.assertEqual((5,), b.lines)
            self.assertIn("normalizeUrl", b.hint)
            self.assertIn("packages/shared/src/index", b.hint)

    def test_acyclic_scc_enforcement_and_cycle_ratchet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            g = self._monorepo_graph(tmp)
            cycles = search.acyclic_violations(
                g,
                scope="modules",
                rule_id="acyclic-workspace-modules",
            )
            self.assertEqual(1, len(cycles))
            c = cycles[0]
            self.assertEqual("ARCH005", c.code)
            self.assertEqual(("packages/billing", "packages/ledger"), c.members)
            self.assertEqual(2, c.edge_count)
            self.assertTrue(len(c.sample_edges) == 2)

            # Grandfathered with exact members and edge count -> 0 active violations
            ratcheted = search.acyclic_violations(
                g,
                scope="modules",
                rule_id="acyclic-workspace-modules",
                baseline_cycles=(("modules", ("packages/billing", "packages/ledger"), 2),),
            )
            self.assertEqual([], ratcheted)

            # Tighter edge count in baseline (1 < 2) -> active violation (cycle expanded)
            expanded = search.acyclic_violations(
                g,
                scope="modules",
                rule_id="acyclic-workspace-modules",
                baseline_cycles=(("modules", ("packages/billing", "packages/ledger"), 1),),
            )
            self.assertEqual(1, len(expanded))


if __name__ == "__main__":
    unittest.main()
