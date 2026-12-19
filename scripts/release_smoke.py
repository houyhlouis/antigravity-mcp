"""Verify installed and source-download MCP catalogs without a real agy."""
import argparse
import asyncio
import hashlib
import json
import os
import stat
import sys
import tempfile
import zipfile
from contextlib import suppress
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from antigravity_local_mcp.catalog_guidance import INSTRUCTIONS
from antigravity_local_mcp.contract import MCP_VERSIONS
from antigravity_local_mcp.platforms import configure_child_watcher
from antigravity_local_mcp.tools import catalog
from scripts import release_check as release
from scripts.live_smoke import CheckFailed, MCPClient
from scripts.release_check import require


def isolated_env(root):
    home = root / "home"
    home.mkdir(mode=0o700, exist_ok=True)
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "LANG", "LC_ALL"}
    env = {k: v for k, v in release.offline_env().items() if k.upper() in allowed or k.startswith("PIP_")}
    env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "roaming"),
               LOCALAPPDATA=str(home / "local"), XDG_CONFIG_HOME=str(home / "config"),
               XDG_STATE_HOME=str(home / "state"), XDG_CACHE_HOME=str(home / "cache"),
               XDG_DATA_HOME=str(home / "data"), TMPDIR=str(root), TMP=str(root), TEMP=str(root),
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def verify_catalog(init, page, version, revision):
    require(isinstance(init, dict) and isinstance(page, dict), "Expected MCP initialization and list results")
    require(init.get("serverInfo") == {"name": "antigravity-mcp", "version": version}, "Wrong server identity")
    require(init.get("protocolVersion") == revision, "Wrong MCP revision")
    require(init.get("instructions") == INSTRUCTIONS, "Wrong server instructions")
    require(canonical(init.get("capabilities")) == canonical({"tools": {"listChanged": False}}),
            "Wrong tool capabilities")
    tools = page.get("tools")
    require(set(page) == {"tools"} and isinstance(tools, list) and len(tools) == 23, "Expected 23 tools")
    require(all(isinstance(tool, dict) and isinstance(tool.get("name"), str) for tool in tools)
            and len({tool["name"] for tool in tools}) == 23, "Missing or duplicate tool names")
    encoded = canonical(tools)
    require(encoded == canonical(catalog(revision)), "Tool catalog differs from checkout")
    return hashlib.sha256(encoded).hexdigest()


async def exchange(command, cwd, env, revision):
    proc = await asyncio.create_subprocess_exec(*command, "serve", cwd=cwd, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=1 << 20)
    try:
        client = MCPClient(proc)
        async with asyncio.timeout(20):
            init = await client.request("initialize", {"protocolVersion": revision, "capabilities": {},
                                        "clientInfo": {"name": "release-check", "version": "1"}})
            await client.write(method="notifications/initialized")
            page = await client.request("tools/list", {})
            proc.stdin.close()
            require(not await proc.stdout.read(1), "Unexpected trailing MCP output")
            require(await proc.wait() == 0, "MCP process exited unsuccessfully")
            return init, page
    except CheckFailed as exc:
        raise ValueError(str(exc)) from exc
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            await asyncio.wait_for(proc.wait(), 5)


def check_stdio(command, directory, version, *, label):
    configure_child_watcher()
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        root = Path(tmp).resolve()
        env = isolated_env(root)
        cwd = root / "unrelated"
        cwd.mkdir()
        for revision in MCP_VERSIONS:
            init, page = asyncio.run(exchange(command, cwd, env, revision))
            fingerprint = verify_catalog(init, page, version, revision)
            print(f"PASS {label} stdio {version} MCP {revision} 23 tools SHA-256 {fingerprint}")


def source_files(path):
    """Read only build inputs and the launcher from a flat or single-root Git ZIP."""
    require(not path.is_symlink() and path.is_file(), "Expected a local source ZIP")
    files, seen = {}, set()
    with zipfile.ZipFile(path) as archive:
        roots = [name.removesuffix("server.py") for name in archive.namelist()
                 if name.split("/")[-1] == "server.py"]
        require(len(roots) == 1 and roots[0].count("/") <= 1, "Expected one source ZIP launcher")
        prefix = roots[0]
        for item in archive.infolist():
            raw = item.orig_filename
            name = str(release.safe_member(raw))
            require(raw == item.filename and raw.startswith(prefix), "Unexpected source ZIP root")
            require(name.casefold() not in seen, "Duplicate source ZIP member")
            seen.add(name.casefold())
            kind = stat.S_IFMT(item.external_attr >> 16)
            require(kind in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)
                    and not (item.is_dir() and item.file_size), "Special source ZIP member")
            if item.is_dir():
                continue
            name = name.removeprefix(prefix)
            if (name in release.PROJECT_FILES or name.startswith(release.PACKAGE + "/")
                    or ("/" not in name and name.endswith(".py"))):
                require(len(files) < 100 and item.file_size <= 1 << 20, "Oversized source ZIP inputs")
                files[name] = archive.read(item)
    return files


def checkout_files():
    files = {}
    for name in release.build_files() | {"server.py"}:
        source = ROOT / name
        require(source.resolve() == source and source.is_file(), f"Expected regular source file {name}")
        files[name] = source.read_bytes()
    return files


def git_inputs(files):
    """Only these two text=auto inputs lack a fixed LF checkout in .gitattributes."""
    result = files.copy()
    for name in ("MANIFEST.in", "LICENSE"):
        content = files.get(name, b"")
        if b"\r\n" in content:
            require(content.count(b"\r\n") == content.count(b"\n"), f"Mixed line endings in {name}")
            result[name] = content.replace(b"\r\n", b"\n")
    return result


def write_files(root, files):
    root.mkdir(mode=0o700)
    for name, content in files.items():
        path = root / release.safe_member(name)
        path.parent.mkdir(exist_ok=True)
        with path.open("xb") as output:
            output.write(content)


def check_source_zip(directory, version, archive=None):
    expected = checkout_files()
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        root = Path(tmp).resolve()
        if archive is None:
            archive = root / "source.zip"
            with zipfile.ZipFile(archive, "x") as output:
                for name, content in expected.items():
                    output.writestr(f"{release.PROJECT}-{version}/{name}", content)
        files = source_files(archive)
        require(git_inputs(files) == git_inputs(expected), "Source ZIP inputs differ from checkout")
        source = root / "source download"
        write_files(source, files)
        check_stdio([sys.executable, "-BE", "-s", "-S", str(source / "server.py")],
                    root, version, label="source ZIP")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-zip", type=Path, required=True, help="trusted local git archive of this checkout")
    check_source_zip(os.getenv("AGY_MCP_TEST_TMP"), release.release_version(), parser.parse_args().source_zip)
