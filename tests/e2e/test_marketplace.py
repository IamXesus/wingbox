# SPDX-License-Identifier: MPL-2.0
# Adapted from aileron-tech/dwg-mcp f4551719d4295bd5f177ae149b5ef475733a55a6.
"""Offline E2E-driver contract checks; no external service is contacted."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core import Failure, check_coverage, inspect_package, post_rpc, run_process


class HarnessTest(unittest.IsolatedAsyncioTestCase):
    def test_scenarios_cover_the_thirteen_hosted_tools(self):
        """/* REQ-HOSTED-E2E-009: each hosted tool has an explicit scenario and every packaged skill has a mapping */"""
        scenarios = json.loads((Path(__file__).parent / "scenarios.json").read_text())
        expected = {
            "build_graph",
            "analyze_impact",
            "describe_module",
            "list_files",
            "read_source",
            "search_source",
            "find_definitions",
            "find_usages",
            "list_dependencies",
            "trace_calls",
            "list_layers",
            "check_boundaries",
            "query_graph",
        }
        self.assertEqual({case["tool"] for case in scenarios["tools"]}, expected)
        self.assertEqual(
            set(scenarios["skills"]), {"wingbox", "wingbox-cli", "wingbox-setup"}
        )
        self.assertTrue(all(case["contains"] for case in scenarios["tools"]))

    def test_inventory_requires_every_declared_skill_and_tool(self):
        """/* REQ-HOSTED-E2E-001: missing declared skill or tool coverage fails before live execution */"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "plugin.zip"
            manifest = {
                "name": "fixture",
                "version": "1",
                "skills": "./skills/",
                "mcpServers": "./.mcp.json",
            }
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(".codex-plugin/plugin.json", json.dumps(manifest))
                archive.writestr(
                    ".mcp.json",
                    json.dumps(
                        {"mcpServers": {"draw": {"url": "https://example.test/mcp"}}}
                    ),
                )
                archive.writestr(
                    "skills/setup/SKILL.md", "---\nname: setup\n---\nFixture"
                )
            inventory = inspect_package(path)
            self.assertEqual(inventory.skills, ("setup",))
            self.assertEqual(len(inventory.sha256), 64)
            check_coverage(inventory.skills, ("parse",), ("setup",), ("parse",))
            with self.assertRaisesRegex(
                Failure, "^declared_inventory_case_mapping_mismatch$"
            ):
                check_coverage(inventory.skills, ("parse",), (), ("parse",))
            with self.assertRaisesRegex(
                Failure, "^declared_inventory_case_mapping_mismatch$"
            ):
                check_coverage(
                    inventory.skills, ("parse", "new_tool"), ("setup",), ("parse",)
                )

    async def test_heartbeats_do_not_extend_total_deadline(self):
        """/* REQ-HOSTED-E2E-002: a total HTTP deadline interrupts endless SSE heartbeats and closes its connection */"""
        closed = asyncio.Event()

        async def handler(reader, writer):
            try:
                await reader.readuntil(b"\r\n\r\n")
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
                )
                await writer.drain()
                for _ in range(100):
                    writer.write(b": keep-alive\n\n")
                    await writer.drain()
                    await asyncio.sleep(0.02)
            except (ConnectionError, asyncio.IncompleteReadError):
                pass
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except ConnectionError:
                    closed.set()  # The expected timeout closed this socket.
                finally:
                    closed.set()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        try:
            url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            with self.assertRaisesRegex(Failure, "^http_total_timeout$"):
                await post_rpc(url, {}, {"id": 1}, timeout=0.15)
            await asyncio.wait_for(closed.wait(), 2)
        finally:
            server.close()
            await server.wait_closed()

    async def test_client_abort_closes_the_connection(self):
        """/* REQ-HOSTED-E2E-003: cancelling an HTTP request closes it without leaving a pending request */"""
        closed = asyncio.Event()

        async def handler(reader, writer):
            try:
                await reader.readuntil(b"\r\n\r\n")
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()
                closed.set()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        try:
            url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            task = asyncio.create_task(post_rpc(url, {}, {"id": 1}, timeout=5))
            await asyncio.sleep(0.1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(closed.wait(), 2)
        finally:
            server.close()
            await server.wait_closed()

    async def test_process_timeout_reaps_owned_child(self):
        """/* REQ-HOSTED-E2E-004: timed out CLI process groups are terminated and reaped */"""
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "pid"
            program = f"import os,time,pathlib;pathlib.Path({str(marker)!r}).write_text(str(os.getpid()));time.sleep(30)"
            with self.assertRaisesRegex(Failure, "^process_total_timeout$"):
                await run_process(
                    [sys.executable, "-c", program], Path(folder), timeout=0.2
                )
            pid = int(marker.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    async def test_process_output_limit_is_enforced(self):
        """/* REQ-HOSTED-E2E-005: excessive process output is bounded and terminated */"""
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(Failure, "^process_output_limit$"):
                await run_process(
                    [sys.executable, "-c", "print('x'*20000)"],
                    Path(folder),
                    timeout=2,
                    limit=1024,
                )

    async def test_large_output_cleanup_cannot_hang(self):
        """/* REQ-HOSTED-E2E-008: cleanup drains a full stdout pipe after termination instead of hanging in process wait */"""
        launch = asyncio.create_subprocess_exec

        async def filled_pipe(*args, **kwargs):
            process = await launch(*args, **kwargs)
            await asyncio.sleep(
                0.1
            )  # Fill the real pipe before the adapter starts reading.
            return process

        with tempfile.TemporaryDirectory() as folder:
            with (
                self.assertRaisesRegex(Failure, "^process_output_limit$"),
                mock.patch("core.asyncio.create_subprocess_exec", filled_pipe),
            ):
                await asyncio.wait_for(
                    run_process(
                        [sys.executable, "-c", "print('x'*10000000)"],
                        Path(folder),
                        timeout=1,
                        limit=1024,
                    ),
                    timeout=2,
                )

    async def test_process_timeout_kills_descendants(self):
        """/* REQ-HOSTED-E2E-007: timeout kills running descendants as well as the direct CLI child */"""
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "descendant"
            child = "import time;time.sleep(30)"
            program = (
                "import subprocess,sys,time,pathlib;"
                f"p=subprocess.Popen([sys.executable,'-c',{child!r}]);"
                f"pathlib.Path({str(marker)!r}).write_text(str(p.pid));time.sleep(30)"
            )
            with self.assertRaisesRegex(Failure, "^process_total_timeout$"):
                await run_process(
                    [sys.executable, "-c", program], Path(folder), timeout=0.5
                )
            pid = marker.read_text()
            _, status = await run_process(
                ["ps", "-o", "stat=", "-p", pid], Path(folder), timeout=2
            )
            self.assertTrue(
                not status.strip() or status.strip().startswith(b"Z"), status
            )

    async def test_http_size_limit_and_response_shape(self):
        """/* REQ-HOSTED-E2E-006: oversized HTTP replies fail explicitly */"""

        async def handler(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 5000\r\nConnection: close\r\n\r\n"
                + b"x" * 5000
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        try:
            url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            with self.assertRaisesRegex(Failure, "^http_response_limit$"):
                await post_rpc(url, {}, {"id": 1}, timeout=2, limit=1000)
        finally:
            server.close()
            await server.wait_closed()


if __name__ == "__main__":
    unittest.main()
