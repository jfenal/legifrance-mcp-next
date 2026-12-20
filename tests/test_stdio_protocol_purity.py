"""Regression test for https://github.com/jfenal/legifrance-mcp-next/issues/16.

Spawns the real stdio entrypoint as a subprocess -- the only way to catch
this class of bug, since every other test in this suite mocks FastMCP
and never exercises a real byte-level stdout stream. stdout is the
JSON-RPC protocol channel under stdio transport: every line on it must
parse as JSON, never a stray log line. This is exactly the manual
verification that originally found the bug, now automated.
"""

import asyncio
import json
import os
import sys

import pytest

pytestmark = pytest.mark.asyncio


async def _send(proc: asyncio.subprocess.Process, message: dict) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(message).encode() + b"\n")
    await proc.stdin.drain()


async def _recv(proc: asyncio.subprocess.Process, timeout: float = 15.0) -> dict:
    assert proc.stdout is not None
    line = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout)
    return json.loads(line)


async def _wait_for_stderr(
    proc: asyncio.subprocess.Process, needle: str, timeout: float = 10.0
) -> str:
    """Poll stderr line-by-line until `needle` shows up.

    Replaces a fixed asyncio.sleep(): returns as soon as the startup line
    lands, and fails loudly (with everything collected so far) if it never
    does -- instead of asserting against a possibly-truncated buffer.
    """
    assert proc.stderr is not None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    collected: list[str] = []
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError
            line = await asyncio.wait_for(proc.stderr.readline(), timeout=remaining)
            if not line:  # EOF: process exited before the line appeared
                break
            text = line.decode(errors="replace")
            collected.append(text.rstrip())
            if needle in text:
                return "\n".join(collected)
    except asyncio.TimeoutError:
        pytest.fail(
            f"startup log {needle!r} never reached stderr within {timeout}s; "
            f"stderr so far: {collected!r}"
        )
    pytest.fail(
        f"process exited before {needle!r} reached stderr; stderr so far: {collected!r}"
    )


def _is_error_response(response: dict) -> bool:
    """True for either a JSON-RPC error object or an isError tool result."""
    if "error" in response:
        return True
    result = response.get("result")
    return isinstance(result, dict) and result.get("isError") is True


@pytest.fixture
async def stdio_server(tmp_path):
    # Inherit the real environment (sys.executable already pins the venv
    # to use; python-dotenv's load_dotenv() will also pick up this repo's
    # own .env if one exists, which is harmless here since the only tool
    # call made in these tests, legifrance_feedback, never touches
    # PISTE) and override only what these tests actually care about.
    env = {**os.environ, "MCP_TRANSPORT_PROTOCOL": "stdio", "ENABLE_AUTH": "False"}
    log_file = tmp_path / "server.log"
    env["LOG_FILE_PATH"] = str(log_file)

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "legifrance_mcp.src.main",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        yield proc, log_file
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                proc.kill()


class TestStdioProtocolPurity:
    async def test_every_stdout_line_is_valid_json_rpc(self, stdio_server):
        proc, _ = stdio_server

        await _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            },
        )
        init_response = await _recv(proc)
        assert init_response["jsonrpc"] == "2.0"
        assert "result" in init_response

        await _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        # A tool that doesn't need real PISTE credentials, and that itself
        # logs (logger.info("discovery_feedback", ...)) -- if logging ever
        # regresses back onto stdout, this call is where it would show up
        # as a non-JSON line interleaved with the real response.
        await _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "legifrance_feedback",
                    "arguments": {
                        "fond_types": ["code_article"],
                        "tools_used": ["rechercher_code"],
                        "action_sequence": ["test call"],
                        "outcome": "test outcome",
                    },
                },
            },
        )
        tool_response = await _recv(proc)
        assert tool_response["jsonrpc"] == "2.0"
        assert "result" in tool_response

    async def test_startup_logging_reaches_stderr_not_stdout(self, stdio_server):
        proc, _ = stdio_server

        # Wait for the startup line to land on stderr (polling, not a fixed
        # sleep), then close stdin so the process exits cleanly.
        await _wait_for_stderr(proc, "Legifrance MCP Server initialized successfully")

        assert proc.stdin is not None
        proc.stdin.close()

        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            pass

        # Nothing was ever requested, so stdout -- the JSON-RPC channel --
        # must still be empty: no log lines, no banners.
        assert proc.stdout is not None
        assert not (await proc.stdout.read()).strip()

    async def test_log_file_captures_startup_message(self, stdio_server):
        proc, log_file = stdio_server

        # The file handler receives the same startup record as the console;
        # wait for the stderr copy, then shut the server down and check the
        # file (StreamHandler flushes per record, so it is already on disk).
        await _wait_for_stderr(proc, "Legifrance MCP Server initialized successfully")

        assert proc.stdin is not None
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            pass

        assert log_file.exists()
        assert "Legifrance MCP Server initialized successfully" in log_file.read_text()

    async def test_error_paths_keep_stdout_pure(self, stdio_server):
        proc, _ = stdio_server

        await _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            },
        )
        assert "result" in await _recv(proc)
        await _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        # Unknown tool: must come back as a protocol-level error, still on
        # the JSON-RPC channel.
        await _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "outil_qui_n_existe_pas", "arguments": {}},
            },
        )
        unknown_tool = await _recv(proc)
        assert unknown_tool["jsonrpc"] == "2.0"
        assert _is_error_response(unknown_tool), unknown_tool

        # Known tool with its required arguments missing: schema validation
        # must reject it the same way, not crash the server or leak logs
        # onto stdout.
        await _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_article", "arguments": {}},
            },
        )
        missing_args = await _recv(proc)
        assert missing_args["jsonrpc"] == "2.0"
        assert _is_error_response(missing_args), missing_args
