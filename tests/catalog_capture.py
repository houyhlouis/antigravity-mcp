"""Capture fresh stdio catalogs for an offline trial.

python -m tests.catalog_capture candidate.json > revisions.json
python -m tests.catalog_trial batch 1 --catalog candidate.json
"""
import argparse
import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from pathlib import Path

from antigravity_local_mcp.contract import MCP_VERSIONS
from antigravity_local_mcp.platforms import configure_child_watcher
from antigravity_local_mcp.security import json_text
from scripts.live_smoke import MCPClient, PROTOCOL, environment, require


@asynccontextmanager
async def connection(setup, version):
    proc = await asyncio.create_subprocess_exec(*setup.command("serve"), cwd=setup.root, env=setup.env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=9 << 20)
    try:
        client = MCPClient(proc)
        init = await client.request("initialize", {"protocolVersion": version, "capabilities": {},
                                    "clientInfo": {"name": "offline catalog", "version": "1"}})
        require(init["protocolVersion"] == version, f"Failed to negotiate {version}")
        require(init["instructions"] and init["capabilities"]["tools"] == {"listChanged": False},
                "Missing instructions or unexpected catalog capabilities")
        await client.write(method="notifications/initialized")
        page = await client.request("tools/list", {})
        require(set(page) == {"tools"} and len(page["tools"]) == 23, "Incomplete tool list")
        size = len(json_text(page).encode())
        require(size < 40000, f"Tool catalog is {size} bytes")
        yield client, init, page
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise


async def capture(destination):
    revisions = {}
    candidate = None
    for version in MCP_VERSIONS:
        with environment(dry_run=True) as setup:
            async with connection(setup, version) as (_, init, page):
                canonical = json.dumps(page["tools"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                revisions[version] = {"catalog_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
                                      "compact_bytes": len(json_text(page).encode())}
                if version == PROTOCOL:
                    candidate = json_text({"instructions": init["instructions"], **page}).encode()
    require(candidate is not None, f"No capture for {PROTOCOL}")
    destination.write_bytes(candidate)
    print(json.dumps({"revisions": revisions, "candidate_sha256": hashlib.sha256(candidate).hexdigest()}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    configure_child_watcher()
    asyncio.run(capture(parser.parse_args().destination))
