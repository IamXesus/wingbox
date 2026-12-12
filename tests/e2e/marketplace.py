"""Sequential, bounded acceptance for an exact Wingbox marketplace ZIP."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import tempfile
import time
import zipfile
from dataclasses import asdict
from pathlib import Path

import jsonschema
from core import (
    Failure,
    JsonObject,
    Reply,
    check_coverage,
    inspect_package,
    is_refused,
    post_rpc,
    read_secret,
    require,
    run_process,
)

ROOT = Path(__file__).resolve().parents[2]
MODERN = "2026-07-28"
LEGACY = "2025-11-25"


def text_result(reply: Reply) -> str:
    require(reply.status == 200 and not is_refused(reply), "unexpected_tool_error")
    result = reply.body.get("result", {})
    require(isinstance(result.get("content"), list), "tool_content_missing")
    texts = [
        row["text"]
        for row in result["content"]
        if row.get("type") == "text" and isinstance(row.get("text"), str)
    ]
    require(bool(texts), "tool_text_missing")
    return "\n".join(texts)


class Runner:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.inventory = inspect_package(args.package)
        self.scenarios = json.loads(
            (Path(__file__).parent / "scenarios.json").read_text()
        )
        self.rows: list[JsonObject] = []
        self.schemas: dict[str, JsonObject] = {}
        self.token = ""
        self.protocol = LEGACY
        self.request_id = 0

    def record(self, name: str, **facts: object) -> None:
        self.rows.append({"case": name, "status": "pass", **facts})

    async def rpc(
        self,
        method: str,
        params: JsonObject | None = None,
        *,
        protocol: str | None = None,
        auth: str = "oauth",
    ) -> Reply:
        await asyncio.sleep(0.15)
        self.request_id += 1
        selected = protocol or self.protocol
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json,text/event-stream",
            "MCP-Protocol-Version": selected,
            "Mcp-Method": method,
        }
        if auth == "oauth":
            headers["Authorization"] = "Bearer " + self.token
        elif auth == "invalid":
            headers["Authorization"] = "Bearer synthetic-invalid-token"
        body_params = dict(params or {})
        if selected == MODERN:
            body_params["_meta"] = {
                "io.modelcontextprotocol/protocolVersion": MODERN,
                "io.modelcontextprotocol/clientInfo": {
                    "name": "wingbox-e2e",
                    "version": "1",
                },
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        if method == "tools/call":
            headers["Mcp-Name"] = body_params["name"]
        return await post_rpc(
            self.inventory.endpoint,
            headers,
            {
                "jsonrpc": "2.0",
                "id": self.request_id,
                "method": method,
                "params": body_params,
            },
            timeout=60 if body_params.get("name") == "build_graph" else 35,
        )

    async def call(
        self, name: str, arguments: JsonObject, *, negative: bool = False
    ) -> Reply:
        if not negative:
            jsonschema.Draft202012Validator(self.schemas[name]["inputSchema"]).validate(
                arguments
            )
        reply = await self.rpc("tools/call", {"name": name, "arguments": arguments})
        if negative:
            require(is_refused(reply), "negative_tool_was_accepted")
        else:
            text_result(reply)
        return reply

    def package_contract(self) -> None:
        """/* REQ-HOSTED-E2E-010: the exact ZIP maps all packaged skills to explicit local or hosted workflows without automatic uploads */"""
        tools = tuple(case["tool"] for case in self.scenarios["tools"])
        check_coverage(
            self.inventory.skills, tools, tuple(self.scenarios["skills"]), tools
        )
        with zipfile.ZipFile(self.args.package) as archive:
            setup = archive.read("skills/wingbox-setup/SKILL.md").decode()
            require(
                "wingbox-cli" in setup and "../wingbox/SKILL.md" in setup,
                "setup_routes_missing",
            )
            server = json.loads(archive.read(".mcp.json"))["mcpServers"]["wingbox"]
            auth = server["extensions"]["com.openai"]["auth"]
            require(
                auth["type"] == "oauth" and auth["resource"] == self.inventory.endpoint,
                "oauth_resource_mismatch",
            )
            require(
                auth["client"]["tokenEndpointAuthMethod"] == "none",
                "unexpected_client_secret_auth",
            )
        self.record(
            "package_routes",
            skills=list(self.inventory.skills),
            evidence="static routing contract, not model behavior",
        )

    async def cli(self) -> None:
        """/* REQ-HOSTED-E2E-011: the installed CLI builds a synthetic graph, reads exact source and reports real local Git changes */"""
        require(
            self.args.cli is not None and self.args.cli.is_file(),
            "live_requires_cli_executable",
        )
        with tempfile.TemporaryDirectory(prefix="wingbox-e2e-") as temporary:
            folder = Path(temporary)
            for name, source in self.scenarios["files"].items():
                require(
                    Path(name).name == name and name.endswith(".py"),
                    "unsafe_fixture_path",
                )
                (folder / name).write_text(source)
            code, output = await run_process(
                [str(self.args.cli), "--version"], folder, timeout=10
            )
            require(code == 0 and b"wingbox" in output, "cli_help_failed")
            self.record("cli_help", version=output.decode().strip())
            code, _ = await run_process(
                [str(self.args.cli), "build", "."], folder, timeout=45
            )
            require(
                code == 0 and (folder / ".wingbox/index.sexp").is_file(),
                "cli_build_failed",
            )
            self.record("cli_build", files=3)
            for name, argv, expected in (
                (
                    "cli_impact",
                    ["impact", "pricing.py"],
                    ["checkout.py", "test_pricing.py"],
                ),
                (
                    "cli_source",
                    ["source", "pricing.py::calculate_total"],
                    ["def calculate_total", "REVIEW_DISCOUNT"],
                ),
            ):
                code, output = await run_process(
                    [str(self.args.cli), *argv], folder, timeout=15
                )
                require(
                    code == 0 and all(word in output.decode() for word in expected),
                    "cli_query_mismatch",
                )
                self.record(name, expected_facts=True)
            for argv in (
                ["git", "init", "--quiet"],
                ["git", "add", "pricing.py", "checkout.py", "test_pricing.py"],
                [
                    "git",
                    "-c",
                    "user.name=Synthetic Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "--quiet",
                    "-m",
                    "Synthetic fixture",
                ],
            ):
                code, _ = await run_process(argv, folder, timeout=15)
                require(code == 0, "synthetic_git_setup_failed")
            path = folder / "pricing.py"
            path.write_text(
                path.read_text().replace(
                    "subtotal - REVIEW_DISCOUNT", "subtotal - REVIEW_DISCOUNT - 1"
                )
            )
            code, output = await run_process(
                [str(self.args.cli), "diff_functions", "HEAD"], folder, timeout=15
            )
            require(
                code == 0 and b"calculate_total" in output, "local_git_change_missing"
            )
            self.record(
                "cli_git_changes",
                changed_function="calculate_total",
                temporary_repository_removed=True,
            )

    async def discovery(self) -> None:
        """/* REQ-HOSTED-E2E-012: discovery records actual modern support or an explicit unsupported response and verifies the supported tool inventory */"""
        for auth in ("none", "invalid"):
            reply = await self.rpc("tools/list", auth=auth)
            require(reply.status == 401, "authentication_not_rejected")
            self.record("reject_auth_" + auth, http_status=reply.status)
        legacy = await self.rpc(
            "initialize",
            {
                "protocolVersion": LEGACY,
                "clientInfo": {"name": "wingbox-e2e", "version": "1"},
                "capabilities": {},
            },
            protocol=LEGACY,
        )
        require(
            legacy.status == 200
            and not is_refused(legacy)
            and legacy.body["result"]["protocolVersion"] == LEGACY,
            "legacy_initialize_failed",
        )
        self.record("legacy_initialize", protocol=LEGACY)
        modern = await self.rpc("server/discover", protocol=MODERN)
        if not is_refused(modern):
            require(
                MODERN in modern.body["result"].get("supportedVersions", []),
                "modern_version_not_declared",
            )
            self.protocol = MODERN
            self.record("modern_discover", supported=True, protocol=MODERN)
        else:
            code = modern.body.get("error", {}).get("code")
            require(code in (-32601, -32022), "unexpected_discovery_failure")
            self.record(
                "modern_discover", supported=False, explicit_error=code, fallback=LEGACY
            )
        reply = await self.rpc("tools/list")
        require(not is_refused(reply), "tool_list_failed")
        self.schemas = {tool["name"]: tool for tool in reply.body["result"]["tools"]}
        mapped = tuple(case["tool"] for case in self.scenarios["tools"])
        check_coverage(
            self.inventory.skills,
            tuple(self.schemas),
            tuple(self.scenarios["skills"]),
            mapped,
        )
        require(
            len(self.schemas) == 13 and "list_changes" not in self.schemas,
            "hosted_tool_inventory_mismatch",
        )
        for schema in self.schemas.values():
            jsonschema.Draft202012Validator.check_schema(schema["inputSchema"])
        self.record("tool_inventory", tools=sorted(self.schemas), schemas_valid=True)

    async def tools(self) -> None:
        """/* REQ-HOSTED-E2E-013: every declared hosted tool executes against the synthetic snapshot with factual assertions and explicit fallback limits */"""
        # Verify the selected synthetic source before rebuilding its graph.
        before = text_result(await self.call("list_files", {}))
        require(
            all(name in before for name in self.scenarios["files"]),
            "synthetic_snapshot_prerequisite_missing",
        )
        for name, source in self.scenarios["files"].items():
            text = text_result(await self.call("read_source", {"target": name}))
            require(
                all(line in text for line in source.splitlines() if line),
                "synthetic_snapshot_content_mismatch",
            )
        for case in self.scenarios["tools"]:
            output = text_result(await self.call(case["tool"], case["arguments"]))
            require(
                all(word.lower() in output.lower() for word in case["contains"]),
                "tool_expected_facts_missing_" + case["tool"],
            )
            self.record(
                case["tool"],
                expected_facts=True,
                assessment=case.get("assessment", "observed_tool_output"),
            )

    async def boundaries(self) -> None:
        """/* REQ-HOSTED-E2E-014: hosted source escape, malformed queries and unavailable Git history fail explicitly and the next valid query succeeds */"""
        for name, tool, args, expected in (
            (
                "outside_source_denied",
                "read_source",
                {"target": "../../etc/passwd"},
                "",
            ),
            ("absolute_source_denied", "read_source", {"target": "/etc/passwd"}, ""),
            (
                "unknown_symbol",
                "find_definitions",
                {"name": "__synthetic_absent_symbol__"},
                "",
            ),
            (
                "malformed_query",
                "query_graph",
                {"expression": "(unknown-e2e-function"},
                "",
            ),
            (
                "history_unavailable",
                "query_graph",
                {"expression": "(diff-functions HEAD)"},
                "history_unavailable",
            ),
            (
                "history_tool_unavailable",
                "list_changes",
                {"ref": "HEAD"},
                "history_unavailable",
            ),
            (
                "invalid_depth",
                "analyze_impact",
                {"target": "pricing.py", "depth": 999},
                "",
            ),
            (
                "invalid_source_range",
                "read_source",
                {"target": "pricing.py", "first": 0},
                "",
            ),
            (
                "unknown_account_argument",
                "list_files",
                {"account_id": "synthetic-other-account"},
                "",
            ),
        ):
            reply = await self.call(tool, args, negative=True)
            if expected:
                require(
                    expected in json.dumps(reply.body),
                    "expected_capability_error_missing",
                )
            self.record(name, rejected=True, capability_error=expected or None)
        output = text_result(await self.call("list_files", {}))
        require(
            all(name in output for name in self.scenarios["files"]), "recovery_failed"
        )
        self.record("recovery", expected_files=True)

    async def execute(self) -> None:
        self.package_contract()
        code, _ = await run_process(
            [
                sys.executable,
                "-m",
                "unittest",
                "discover",
                "-s",
                str(Path(__file__).parent),
            ],
            ROOT,
            timeout=30,
        )
        require(code == 0, "offline_harness_tests_failed")
        self.record("harness_deadlines_abort_cleanup", external_network=False)
        if not self.args.live:
            return
        require(self.args.token_file is not None, "live_requires_reviewer_token")
        self.token = read_secret(
            self.args.token_file, "access_token", service="wingbox"
        )
        await self.cli()
        await self.discovery()
        await self.tools()
        await self.boundaries()
        completed = {row["case"] for row in self.rows}
        require(
            {case for cases in self.scenarios["skills"].values() for case in cases}
            <= completed,
            "mapped_case_not_executed",
        )


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--cli", type=Path)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--agent-report", type=Path)
    parser.add_argument("--deadline", type=float, default=300)
    args = parser.parse_args()
    require(not args.receipt.exists(), "receipt_already_exists")
    os.environ["WINGBOX_JOBS"] = "1"
    runner = Runner(args)
    started = time.monotonic()
    status, error = "pass", ""
    try:
        require(0 < args.deadline <= 600, "deadline_out_of_range")
        async with asyncio.timeout(args.deadline):
            await runner.execute()
    except (
        Failure,
        TimeoutError,
        OSError,
        ValueError,
        KeyError,
        jsonschema.ValidationError,
    ) as failure:
        status = "fail"
        error = str(failure) if isinstance(failure, Failure) else type(failure).__name__
    report = {
        "schema_version": 1,
        "status": status,
        "scope": "live_protocol_and_cli"
        if args.live
        else "offline_harness_and_package",
        "error": error,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "package": asdict(runner.inventory),
        "cases": runner.rows,
        "skill_case_mapping": runner.scenarios["skills"],
        "tool_case_mapping": runner.scenarios["tools"],
        "model_behavior": {
            "claimed_by_this_runner": False,
            "separate_report_sha256": hashlib.sha256(
                args.agent_report.read_bytes()
            ).hexdigest()
            if args.agent_report
            else None,
        },
        "limits": {
            "global_seconds": args.deadline,
            "http_seconds": 35,
            "build_seconds": 60,
            "http_bytes": 8388608,
            "process_output_bytes": 1048576,
            "automatic_retries": 0,
        },
        "not_claimed": [
            "Native ChatGPT installation or model skill-following",
            "Architecture compliance from a three-file fixture",
            "Exact function-call edges when module fallback is returned",
            "Cross-account source isolation from merely rejecting an account argument",
            "Remote worker teardown from local harness cancellation tests",
        ],
    }
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps(
            {
                "status": status,
                "scope": report["scope"],
                "cases": len(runner.rows),
                "error": error,
            }
        )
    )
    return 0 if status == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
