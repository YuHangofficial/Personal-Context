"""Helpers shared by the PAC-G01 tests: a real MCP server over stdio."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


def _payload(result):
    for block in result.content:
        text = getattr(block, 'text', None)
        if text:
            try:
                value = json.loads(text)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    return None


def mcp_calls(data_dir, key_file, calls, timeout=60):
    """Run `calls` ([(tool, arguments), ...]) through one real MCP stdio server.

    Returns one `(is_error, payload, text)` per call, where `payload` is the
    JSON object the tool returned (or None) and `text` is everything the tool
    wrote back, for "this must never appear" assertions.
    """
    async def scenario():
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / 'main.py'), '--data-dir', str(data_dir),
                  'mcp', '--key-file', str(key_file)])
        outcome = []
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                for tool, arguments in calls:
                    result = await session.call_tool(tool, arguments)
                    text = ' '.join(getattr(block, 'text', '') or '' for block in result.content)
                    outcome.append((bool(result.is_error), _payload(result), text))
        return outcome
    return asyncio.run(asyncio.wait_for(scenario(), timeout=timeout))
