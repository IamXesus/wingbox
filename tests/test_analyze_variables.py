"""Module analysis keeps the variable facts already present in the graph."""
from __future__ import annotations

import contextlib
import io

from scripts import code_graph_search
from tests.test_mcp_server import McpSession, _call, _initialize, _make_shop, _texts
from tests.test_review_wp2_query import TemporaryProject, run, write_graph


class AnalyzeVariablesTest(TemporaryProject):
    def test_analysis_includes_only_target_module_variables(self) -> None:
        """/* REQ-CS-234: analyze and quick include matching sidecar variables with
        their source lines, preserve functions and count all returned entities. */"""
        write_graph(
            self.root,
            {"pricing": "py", "other": "py"},
            ("(fn pricing calculate_total 3)",),
            ("(var pricing DISCOUNT 1)", "(var other OTHER_RATE 2)"),
        )
        for command in ("analyze", "quick"):
            with self.subTest(command=command):
                status, output = run(self.root, command, "pricing")
                self.assertEqual(0, status)
                self.assertIn("(var pricing DISCOUNT 1 :lang py)", output)
                self.assertIn("(fn pricing calculate_total 3 :lang py)", output)
                self.assertNotIn("OTHER_RATE", output)
                self.assertIn("(analyze-summary pricing :entities 2 ", output)

    def test_analysis_rejects_stale_sidecar_variable_facts(self) -> None:
        """/* REQ-CS-235: analyze never attributes variables from a sidecar whose
        digest does not match the current graph, and reports that mismatch. */"""
        path = write_graph(
            self.root, {"pricing": "py"}, ("(fn pricing calculate_total 3)",),
            ("(var pricing DISCOUNT 1)",),
        )
        path.write_text(path.read_text(encoding="utf-8") + "; changed graph\n", encoding="utf-8")
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            status = code_graph_search.main([
                "analyze", "pricing", "--map", str(path), "--root", str(self.root),
            ])
        self.assertEqual(0, status)
        self.assertNotIn("DISCOUNT", output.getvalue())
        self.assertIn("uses-stale", errors.getvalue())

    def test_mcp_describes_a_variable_found_in_the_same_built_graph(self) -> None:
        """/* REQ-MCP-047: after a real build, describe_module returns the same
        Python constant that find_definitions finds, including its source line. */"""
        _make_shop(self.root)
        (self.root / "shop" / "pricing.py").write_text(
            "DISCOUNT = 5\n\ndef total(items):\n    return sum(items) - DISCOUNT\n",
            encoding="utf-8",
        )
        session = McpSession(self.root, [
            _initialize(),
            _call(2, "build_graph", {}),
            _call(3, "find_definitions", {"name": "DISCOUNT", "kind": "any"}),
            _call(4, "describe_module", {"module": "shop/pricing.py"}),
        ])
        for identifier in (2, 3, 4):
            self.assertFalse(session.reply(identifier)["result"]["isError"], session.reply(identifier))
        self.assertIn("DISCOUNT", _texts(session.reply(3))[0])
        described = _texts(session.reply(4))[0]
        self.assertIn("(var shop/pricing DISCOUNT 1 :lang py)", described)
        self.assertIn("(fn shop/pricing total 3 :lang py)", described)
        self.assertIn("(analyze-summary shop/pricing :entities 2 ", described)
