"""Tests for formal `arch:` config schema, `wingbox arch init --ratchet`, `wingbox arch check`, and Codex `apply_patch` hook."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from scripts.architecture.arch_engine import (  # noqa: E402
    BaselineStore,
    GraphEdge,
    NodeArchInfo,
    check_arch,
    evaluate_arch,
    init_arch_ratchet,
    parse_baseline_sexp,
    render_baseline_sexp,
)
from scripts.architecture.config import (  # noqa: E402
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
    render_config,
)
from scripts.architecture.library import load_library  # noqa: E402
from scripts.architecture.plan import RepositoryPlan  # noqa: E402
from wingbox import cli, freshness  # noqa: E402

LIBRARY = load_library()


class ArchConfigSchemaTest(unittest.TestCase):
    def test_parse_and_roundtrip_formal_arch_schema(self) -> None:
        yaml_text = """version: 2
parts: {}
arch:
  default_policy: closed
  check_type_only: true
  tests: ["**/*.test.ts"]
  modules:
    - id: shared
      root: packages/shared
      globs: ["packages/shared/src/**"]
      tags: ["tier:foundation"]
    - id: api
      root: packages/api
      globs: ["packages/api/src/**"]
      tags: ["tier:service"]
  layers:
    - part: packages/api
      strict_downward: false
      composition_roots: ["packages/api/src/index.ts"]
      ranks:
        - id: domain
          rank: 0
          paths: ["src/domain/**"]
          pins:
            - file: "src/api/constants.ts"
              reason: "Pure constants shared with domain"
        - id: infra
          rank: 1
          paths: ["src/infra/**"]
  allow:
    - id: allow-api-shared
      from: ["api"]
      to: ["shared"]
  forbid:
    - id: no-domain-infra
      from: ["*#domain"]
      to: ["*#infra"]
      include_type_only: true
      reason: "Domain must stay pure"
      use_instead: ["shared"]
  acyclic:
    - id: acyclic-modules
      scope: modules
      targets: ["*"]
  public_exports:
    - module: shared
      entrypoints: ["packages/shared/src/index.ts"]
  required:
    - id: entry-wires-root
      from: "packages/api/src/index.ts"
      must_import: "packages/api/src/composition/**"
  ratchet:
    baseline_file: ".wingbox/baseline.sexp"
    mode: "strict-shrink"
"""
        parsed = parse_config(yaml_text, LIBRARY)
        self.assertIsInstance(parsed, ConfigOk)
        assert isinstance(parsed, ConfigOk)
        self.assertEqual(parsed.version, 2)
        self.assertIsNotNone(parsed.arch)
        assert parsed.arch is not None
        self.assertEqual(parsed.arch.default_policy, "closed")
        self.assertEqual(len(parsed.arch.modules), 2)
        self.assertEqual(parsed.arch.layers[0].ranks[0].pins[0].file, "src/api/constants.ts")
        self.assertEqual(parsed.arch.forbid[0].id, "no-domain-infra")
        self.assertEqual(parsed.arch.required[0].id, "entry-wires-root")

        rendered = render_config(RepositoryPlan(parts=(), roots=()), LIBRARY, "2026-12-12", arch=parsed.arch)
        reparsed = parse_config(rendered, LIBRARY)
        self.assertIsInstance(reparsed, ConfigOk)
        assert isinstance(reparsed, ConfigOk)
        self.assertEqual(reparsed.arch, parsed.arch)

    def test_pin_requires_non_empty_reason(self) -> None:
        yaml_text = """version: 2
parts: {}
arch:
  layers:
    - part: packages/api
      ranks:
        - id: domain
          rank: 0
          pins:
            - file: "src/api/constants.ts"
              reason: ""
"""
        parsed = parse_config(yaml_text, LIBRARY)
        self.assertIsInstance(parsed, ConfigErr)
        assert isinstance(parsed, ConfigErr)
        self.assertIn("reason", parsed.error)


class ArchEnginePureRulesTest(unittest.TestCase):
    def test_evaluates_forbid_layer_cycle_deep_import_and_required(self) -> None:
        arch = ArchConfig(
            default_policy="closed",
            modules=(
                ModuleConfig(id="shared", root="packages/shared"),
                ModuleConfig(id="api", root="packages/api"),
                ModuleConfig(id="worker", root="packages/worker"),
            ),
            layers=(
                LayerGroupConfig(
                    part="packages/api",
                    ranks=(
                        LayerRankConfig(id="domain", rank=0, paths=("src/domain/**",)),
                        LayerRankConfig(id="infra", rank=1, paths=("src/infra/**",)),
                    ),
                ),
            ),
            allow=(AllowRuleConfig(id="api-to-shared", from_selectors=("api",), to_selectors=("shared",)),),
            forbid=(
                ForbidRuleConfig(
                    id="no-api-worker",
                    from_selectors=("api",),
                    to_selectors=("worker",),
                    bidirectional=True,
                    reason="Services must not import each other directly",
                    use_instead=("shared",),
                ),
            ),
            acyclic=(AcyclicRuleConfig(id="acyclic-mods", scope="modules", targets=("*",)),),
            public_exports=(
                PublicExportsConfig(module="shared", entrypoints=("packages/shared/src/index.ts",)),
            ),
            required=(
                RequiredEdgeConfig(
                    id="req-composition",
                    from_pattern="packages/api/src/index.ts",
                    must_import="packages/api/src/composition/**",
                ),
            ),
            ratchet=RatchetConfig(mode="strict-shrink"),
        )
        nodes = {
            "packages/shared/src/index.ts": NodeArchInfo("packages/shared/src/index.ts", "shared", "packages/shared", "", None, "entrypoint", frozenset()),
            "packages/shared/src/internal.ts": NodeArchInfo("packages/shared/src/internal.ts", "shared", "packages/shared", "", None, "source", frozenset()),
            "packages/api/src/domain/order.ts": NodeArchInfo("packages/api/src/domain/order.ts", "api", "packages/api", "domain", 0, "source", frozenset()),
            "packages/api/src/infra/db.ts": NodeArchInfo("packages/api/src/infra/db.ts", "api", "packages/api", "infra", 1, "source", frozenset()),
            "packages/api/src/index.ts": NodeArchInfo("packages/api/src/index.ts", "api", "packages/api", "", None, "source", frozenset()),
            "packages/worker/src/job.ts": NodeArchInfo("packages/worker/src/job.ts", "worker", "packages/worker", "", None, "source", frozenset()),
        }
        edges = [
            # ARCH001: domain -> infra
            GraphEdge("packages/api/src/domain/order.ts", "packages/api/src/infra/db.ts", line=2, specifier="../infra/db"),
            # ARCH002 + ARCH003: api -> worker
            GraphEdge("packages/api/src/infra/db.ts", "packages/worker/src/job.ts", line=4, specifier="../../worker/src/job"),
            # ARCH005: worker -> api closes cycle
            GraphEdge("packages/worker/src/job.ts", "packages/api/src/index.ts", line=3, specifier="../../api/src/index"),
            # ARCH004: deep import into shared internal
            GraphEdge("packages/api/src/infra/db.ts", "packages/shared/src/internal.ts", line=5, specifier="../../shared/src/internal"),
        ]
        res = evaluate_arch("/tmp/repo", arch, nodes, edges, BaselineStore(), today="2026-12-12")
        codes = {v.code for v in res.violations}
        self.assertEqual(res.exit_code, 1)
        self.assertIn("ARCH001", codes)
        self.assertIn("ARCH002", codes)
        self.assertIn("ARCH003", codes)
        self.assertIn("ARCH004", codes)
        self.assertIn("ARCH005", codes)
        self.assertIn("ARCH007", codes)

        # Grandfathering everything except ARCH007 (required is never grandfathered)
        baseline_text = render_baseline_sexp(res.violations, "2026-12-12")
        store = parse_baseline_sexp(baseline_text)
        res2 = evaluate_arch("/tmp/repo", arch, nodes, edges, store, today="2026-12-12")
        self.assertEqual([v.code for v in res2.violations], ["ARCH007"])
        self.assertGreaterEqual(res2.baselined_count, 5)


class ArchCliEndToEndTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name)) / "monorepo"
        self.root.mkdir()
        self._write({
            "package.json": json.dumps({"name": "monorepo", "workspaces": ["packages/*"]}),
            "packages/shared/package.json": json.dumps({"name": "@demo/shared", "main": "src/index.ts"}),
            "packages/shared/src/index.ts": "export { formatId } from './internal';\n",
            "packages/shared/src/internal.ts": "export function formatId(id: string): string { return id.trim(); }\n",
            "packages/api/package.json": json.dumps({"name": "@demo/api", "main": "src/index.ts"}),
            "packages/api/src/index.ts": "import { formatId } from '@demo/shared';\nexport const handle = (id: string) => formatId(id);\n",
            "packages/worker/package.json": json.dumps({"name": "@demo/worker", "main": "src/index.ts"}),
            "packages/worker/src/index.ts": "import { formatId } from '@demo/shared';\nexport const runJob = (id: string) => formatId(id);\n",
            "packages/worker/src/secret.ts": "export const secretHelper = () => 42;\n",
        })

    def _write(self, files: dict[str, str]) -> None:
        for rel, content in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    def _run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_arch_init_ratchet_and_check_files_json(self) -> None:
        code, _out, err = self._run_cli("build", str(self.root))
        self.assertEqual(code, 0, err)

        code, out, err = self._run_cli("arch", "init", "--ratchet", "--root", str(self.root), "--format", "json")
        self.assertEqual(code, 0, err)
        init_doc = json.loads(out)
        self.assertEqual(init_doc["status"], "ok")
        self.assertEqual(init_doc["modules"], 3)
        self.assertEqual(init_doc["activeViolationsAfter"], 0)
        self.assertTrue((self.root / ".wingbox/config.yaml").is_file())
        self.assertTrue((self.root / ".wingbox/baseline.sexp").is_file())

        # Clean check passes
        code, out, err = self._run_cli("arch", "check", "--root", str(self.root), "--format", "json")
        self.assertEqual(code, 0, err)
        check_doc = json.loads(out)
        self.assertEqual(check_doc["status"], "pass")
        self.assertEqual(check_doc["counts"]["active"], 0)

        # Introduce forbidden cross-module + deep import on disk WITHOUT rebuilding graph
        self._write({
            "packages/api/src/index.ts": (
                "import { formatId } from '@demo/shared';\n"
                "import { secretHelper } from '../../worker/src/secret';\n"
                "export const handle = (id: string) => formatId(id) + secretHelper();\n"
            ),
        })
        code, out, err = self._run_cli(
            "arch", "check", "--root", str(self.root),
            "--files", "packages/api/src/index.ts", "--format", "json",
        )
        self.assertEqual(code, 1, err)
        fail_doc = json.loads(out)
        self.assertEqual(fail_doc["status"], "fail")
        self.assertGreaterEqual(fail_doc["counts"]["active"], 1)
        codes = {v["code"] for v in fail_doc["violations"]}
        self.assertIn("ARCH003", codes)  # unlisted cross-module api -> worker
        self.assertIn("ARCH004", codes)  # deep import into worker/src/secret.ts
        for v in fail_doc["violations"]:
            self.assertEqual(v["file"], "packages/api/src/index.ts")
            self.assertEqual(v["line"], 2)
            self.assertTrue(v["rule"])
            self.assertTrue(v["message"])
            self.assertTrue(v["remediation"])

        # S-exp format also works
        code_sexp, out_sexp, _ = self._run_cli(
            "arch", "check", "--root", str(self.root),
            "--files", "packages/api/src/index.ts", "--format", "sexp",
        )
        self.assertEqual(code_sexp, 1)
        self.assertIn("(arch-check :status fail", out_sexp)
        self.assertIn("(arch-violation ARCH003", out_sexp)

        # Create a 2-way module cycle (api <-> worker) so --force ratchet grandfathers the cycle into baseline.sexp
        self._write({
            "packages/worker/src/index.ts": (
                "import { formatId } from '@demo/shared';\n"
                "import { handle } from '../../api/src/index';\n"
                "export const runJob = (id: string) => handle(formatId(id));\n"
            ),
        })
        # Without --force, re-running init refuses
        code_reinit, _, _ = self._run_cli("arch", "init", "--ratchet", "--root", str(self.root))
        self.assertEqual(code_reinit, 1)
        code_force, out_force, err_force = self._run_cli(
            "arch", "init", "--ratchet", "--force", "--root", str(self.root), "--format", "json",
        )
        self.assertEqual(code_force, 0, err_force)
        force_doc = json.loads(out_force)
        self.assertGreaterEqual(force_doc["baselined"], 1)

        # Now check passes because the legacy cycle was grandfathered
        code_pass, out_pass, err_pass = self._run_cli("arch", "check", "--root", str(self.root), "--format", "json")
        self.assertEqual(code_pass, 0, f"{err_pass}\n{out_pass}")

        # Fix the cycle -> --strict should exit 2 until ratchet --shrink
        self._write({
            "packages/api/src/index.ts": "import { formatId } from '@demo/shared';\nexport const handle = (id: string) => formatId(id);\n",
            "packages/worker/src/index.ts": "import { formatId } from '@demo/shared';\nexport const runJob = (id: string) => formatId(id);\n",
        })
        code_build2, _, _ = self._run_cli("build", str(self.root))
        self.assertEqual(code_build2, 0)
        code_strict, out_strict, _ = self._run_cli("arch", "check", "--root", str(self.root), "--strict", "--format", "json")
        self.assertEqual(code_strict, 2, out_strict)

        code_shrink, out_shrink, _ = self._run_cli("arch", "ratchet", "--shrink", "--root", str(self.root))
        self.assertEqual(code_shrink, 0)
        self.assertIn("removed", out_shrink)

        code_strict_after, _, _ = self._run_cli("arch", "check", "--root", str(self.root), "--strict", "--format", "json")
        self.assertEqual(code_strict_after, 0)


class CodexApplyPatchHookTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name)) / "repo"
        self.root.mkdir()
        (self.root / "src").mkdir()
        (self.root / "src/a.ts").write_text("export const a = 1;\n", encoding="utf-8")
        (self.root / "src/b.ts").write_text("export const b = 2;\n", encoding="utf-8")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["build", str(self.root)]), 0)

    def test_apply_patch_dict_payload_marks_multiple_files_dirty(self) -> None:
        patch = (
            "*** Begin Patch\n"
            "*** Update File: src/a.ts\n"
            "@@\n-export const a = 1;\n+export const a = 2;\n"
            "*** Update File: src/b.ts\n"
            "@@\n-export const b = 2;\n+export const b = 3;\n"
            "*** End Patch\n"
        )
        payload = {
            "hook_event_name": "PostToolUse",
            "tool_name": "apply_patch",
            "cwd": str(self.root),
            "tool_input": {"input": patch},
            "tool_response": {"success": True},
        }
        freshness.run_post_edit(json.dumps(payload))
        state = freshness.read_state(str(self.root))
        self.assertTrue(state.dirty)
        self.assertIn("src/a.ts", state.changed_files)
        self.assertIn("src/b.ts", state.changed_files)

    def test_apply_patch_freeform_string_payload_marks_file_dirty(self) -> None:
        patch = "*** Begin Patch\n*** Update File: src/a.ts\n@@\n-a\n+b\n*** End Patch\n"
        payload = {
            "tool_name": "apply_patch",
            "cwd": str(self.root),
            "tool_input": patch,
        }
        freshness.run_post_edit(json.dumps(payload))
        state = freshness.read_state(str(self.root))
        self.assertTrue(state.dirty)
        self.assertIn("src/a.ts", state.changed_files)

    def test_apply_patch_files_list_payload_marks_files_dirty(self) -> None:
        payload = {
            "tool_name": "apply_patch",
            "cwd": str(self.root),
            "tool_input": {"files": ["src/a.ts", "src/b.ts"]},
        }
        freshness.run_post_edit(json.dumps(payload))
        state = freshness.read_state(str(self.root))
        self.assertTrue(state.dirty)
        self.assertEqual(set(state.changed_files.keys()), {"src/a.ts", "src/b.ts"})

    def test_failed_apply_patch_without_disk_change_does_not_mark_dirty(self) -> None:
        payload = {
            "tool_name": "apply_patch",
            "cwd": str(self.root),
            "tool_input": {"input": "*** Begin Patch\n*** Update File: src/a.ts\n*** End Patch\n"},
            "tool_response": {"success": False, "error": "patch failed"},
        }
        freshness.run_post_edit(json.dumps(payload))
        state = freshness.read_state(str(self.root))
        self.assertFalse(state.dirty)
