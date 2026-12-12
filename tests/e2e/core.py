# SPDX-License-Identifier: MPL-2.0
# Adapted from aileron-tech/dwg-mcp f4551719d4295bd5f177ae149b5ef475733a55a6.
"""Bounded I/O adapters for explicit marketplace acceptance runs."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import signal
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeAlias, cast

import httpx

JsonObject: TypeAlias = dict[str, Any]  # Untyped JSON only at this wire/test adapter.


class Failure(Exception):
    """A check failed; messages deliberately exclude credentials and replies."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise Failure(code)


@dataclass(frozen=True)
class Inventory:
    name: str
    version: str
    sha256: str
    skills: tuple[str, ...]
    endpoint: str
    server: str


@dataclass(frozen=True)
class Reply:
    status: int
    body: JsonObject


def inspect_package(path: Path) -> Inventory:
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or any(".." in Path(n).parts for n in names):
            raise Failure("unsafe_package_paths")
        if sum(x.file_size for x in archive.infolist()) > 10 * 1024 * 1024:
            raise Failure("package_too_large")
        manifest = json.loads(archive.read(".codex-plugin/plugin.json"))
        prefix = manifest["skills"].removeprefix("./").rstrip("/") + "/"
        skills = tuple(
            sorted(
                n[len(prefix) :].split("/")[0]
                for n in names
                if n.startswith(prefix) and n.endswith("/SKILL.md")
            )
        )
        servers = json.loads(archive.read(manifest["mcpServers"].removeprefix("./")))[
            "mcpServers"
        ]
        if len(servers) != 1:
            raise Failure("expected_one_declared_server")
        name, server = next(iter(servers.items()))
        return Inventory(
            manifest["name"],
            manifest["version"],
            hashlib.sha256(path.read_bytes()).hexdigest(),
            skills,
            server["url"],
            name,
        )


def check_coverage(
    skills: tuple[str, ...],
    tools: tuple[str, ...],
    mapped_skills: tuple[str, ...],
    mapped_tools: tuple[str, ...],
) -> None:
    if set(skills) != set(mapped_skills) or set(tools) != set(mapped_tools):
        raise Failure("declared_inventory_case_mapping_mismatch")


async def post_rpc(
    url: str,
    headers: dict[str, str],
    payload: JsonObject,
    *,
    timeout: float = 35,
    limit: int = 8 * 1024 * 1024,
) -> Reply:
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout), follow_redirects=False, trust_env=False
            ) as client:
                async with client.stream(
                    "POST", url, headers=headers, json=payload
                ) as response:
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        size += len(chunk)
                        if size > limit:
                            raise Failure("http_response_limit")
                        chunks.append(chunk)
                    raw = b"".join(chunks).decode("utf-8")
                    if not raw:
                        return Reply(response.status_code, {})
                    if "text/event-stream" in response.headers.get("content-type", ""):
                        events = [
                            line[5:].strip()
                            for line in raw.splitlines()
                            if line.startswith("data:")
                        ]
                        if len(events) != 1:
                            raise Failure("expected_one_sse_result")
                        raw = events[0]
                    try:
                        body = json.loads(raw)
                    except json.JSONDecodeError:
                        if response.status_code >= 400:
                            return Reply(response.status_code, {})
                        raise Failure("malformed_json_reply") from None
                    if not isinstance(body, dict):
                        raise Failure("unexpected_reply_shape")
                    if response.status_code == 200 and payload.get("id") is not None:
                        if (
                            body.get("jsonrpc") != "2.0"
                            or body.get("id") != payload["id"]
                        ):
                            raise Failure("jsonrpc_identity_mismatch")
                    return Reply(response.status_code, body)
    except (TimeoutError, httpx.TimeoutException):
        raise Failure("http_total_timeout") from None
    except httpx.HTTPError:
        raise Failure("http_transport_error") from None


async def run_process(
    argv: list[str], cwd: Path, *, timeout: float = 60, limit: int = 1024 * 1024
) -> tuple[int, bytes]:
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    chunks: list[bytes] = []
    size = 0
    try:
        async with asyncio.timeout(timeout):
            assert process.stdout is not None
            while chunk := await process.stdout.read(65536):
                size += len(chunk)
                if size > limit:
                    raise Failure("process_output_limit")
                chunks.append(chunk)
            code = await process.wait()
            return code, b"".join(chunks)
    except TimeoutError:
        raise Failure("process_total_timeout") from None
    finally:
        # A shell-free POSIX process group belongs to this invocation only.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            logging.getLogger(__name__).debug("Owned process group already exited")
        # A terminated process can still have a paused, unread stdout pipe.
        # Drain it before waiting; otherwise wait() can hang after SIGKILL.
        try:
            await asyncio.wait_for(process.communicate(), timeout=5)
        except TimeoutError:
            raise Failure("process_cleanup_timeout") from None


def read_secret(path: Path, field: str, *, service: str = "") -> str:
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise Failure("credential_file_must_be_private")
    raw = json.loads(path.read_text())
    if service:
        candidates = (
            [row for row in raw if row.get("service") == service]
            if isinstance(raw, list)
            else []
        )
        if len(candidates) != 1:
            raise Failure("credential_service_ambiguous")
        raw = candidates[0]
    value = raw.get(field)
    if not isinstance(value, str) or not value:
        raise Failure("missing_credential_field")
    return value


def structured(reply: Reply) -> JsonObject:
    result = reply.body.get("result", {})
    if reply.status != 200 or reply.body.get("error") or result.get("isError"):
        raise Failure("unexpected_tool_error")
    if isinstance(result.get("structuredContent"), dict):
        return cast(JsonObject, result["structuredContent"])
    for entry in result.get("content", []):
        if entry.get("type") == "text":
            try:
                value = json.loads(entry["text"])
            except json.JSONDecodeError:
                continue  # Other human-readable text blocks are not structured data.
            if isinstance(value, dict):
                return value
    raise Failure("missing_structured_result")


def is_refused(reply: Reply) -> bool:
    return (
        reply.status >= 400
        or bool(reply.body.get("error"))
        or reply.body.get("result", {}).get("isError") is True
    )
