"""The release smoke must use the intended build and reject changed inputs."""
import copy
import hashlib
import io
import os
import stat
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from antigravity_local_mcp import __version__
from antigravity_local_mcp.catalog_guidance import INSTRUCTIONS
from antigravity_local_mcp.contract import MCP_VERSIONS
from antigravity_local_mcp.tools import catalog
from scripts import release_smoke as smoke, upgrade_check as upgrade


class ReleaseSmoke(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory(dir=os.getenv("AGY_MCP_TEST_TMP")))
        self.root = Path(temp).resolve()
        self.archive = self.root / "source.zip"

    def zip(self, files):
        with zipfile.ZipFile(self.archive, "w") as output:
            output.comment = upgrade.BASE.encode()  # A comment is not proof of a historical build.
            for name, content in files.items():
                entry = zipfile.ZipInfo("download/" + name)
                if content is None:
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                output.writestr(entry, content or b"target")

    def test_real_source_stdio_is_independent_of_checkout_and_user_environment(self):
        files = smoke.git_inputs(smoke.checkout_files())
        for name in ("LICENSE", "MANIFEST.in"):
            files[name] = files[name].replace(b"\n", b"\r\n")
        self.zip({**files, "docs/readme.md": b"other tracked file", "tests/helper.py": b"raise SystemExit(1)"})
        output = io.StringIO()
        exchange = smoke.exchange

        async def check(command, cwd, env, revision):
            source = Path(command[-1])
            self.assertTrue(source.is_relative_to(self.root))
            self.assertEqual(source.read_bytes(), files["server.py"])
            self.assertFalse((source.parent / "tests").exists())
            self.assertFalse(cwd.is_relative_to(source.parent))
            self.assertEqual(list(cwd.iterdir()), [])
            for name in ("HOME", "USERPROFILE", "XDG_STATE_HOME", "APPDATA"):
                self.assertTrue(Path(env[name]).is_relative_to(self.root))
            self.assertFalse({"PYTHONHOME", "PYTHONPATH", "FAKE_AGY_LOG"} & env.keys())
            return await exchange(command, cwd, env, revision)

        with patch.dict(os.environ, PYTHONHOME="bad", PYTHONPATH="bad", FAKE_AGY_LOG="bad"), \
                patch.object(smoke, "exchange", check), redirect_stdout(output):
            smoke.check_source_zip(self.root, __version__, self.archive)
        self.assertEqual(list(self.root.iterdir()), [self.archive])
        for revision in MCP_VERSIONS:
            digest = hashlib.sha256(smoke.canonical(catalog(revision))).hexdigest()
            self.assertIn(f"MCP {revision} 23 tools SHA-256 {digest}", output.getvalue())

    def test_zip_rejects_changed_sources_and_unsafe_members_before_launch(self):
        files = smoke.git_inputs(smoke.checkout_files())
        for name, content in (("server.py", b"pass"), ("server.py", files["server.py"].replace(b"\n", b"\r\n")),
                              ("LICENSE", files["LICENSE"] + b"changed"), ("MANIFEST.in", b"include *"),
                              ("antigravity_local_mcp/cli.py", None), ("antigravity_local_mcp/extra.py", b"pass"),
                              ("LICENSE", files["LICENSE"].replace(b"\n", b"\r\n", 1)), ("Server.py", b"pass"),
                              ("../outside", b"x"), ("docs/../../x", b"x"), ("another/server.py", b"pass")):
            with self.subTest(name=name), patch.object(smoke, "check_stdio") as launch:
                self.zip({**files, name: content})
                with self.assertRaises(ValueError):
                    smoke.check_source_zip(self.root, __version__, self.archive)
                launch.assert_not_called()
                self.assertEqual(list(self.root.iterdir()), [self.archive])
        self.zip(files)
        with self.assertRaisesRegex(ValueError, upgrade.BASE):
            upgrade.previous_files(self.archive, self.root, {})

    def test_reject_wrong_identity_revision_and_subtle_catalog_changes(self):
        rev = MCP_VERSIONS[-1]
        init = {"serverInfo": {"name": "antigravity-mcp", "version": __version__}, "protocolVersion": rev,
                "instructions": INSTRUCTIONS, "capabilities": {"tools": {"listChanged": False}}}
        tools = catalog(rev)
        for field in init:
            with self.subTest(field=field), self.assertRaises(ValueError):
                smoke.verify_catalog({**init, field: "wrong"}, {"tools": tools}, __version__, rev)
        changed = copy.deepcopy(tools)
        changed[0]["annotations"]["readOnlyHint"] = 1  # Equal to True in Python, distinct on the wire.
        self.assertEqual(changed, tools)
        for page in ({"tools": tools, "nextCursor": "extra"}, {"tools": tools[:-1]}, {"tools": changed},
                     {"tools": [tools[1], *tools[1:]]}, {"tools": list(reversed(tools))}):
            with self.assertRaises(ValueError):
                smoke.verify_catalog(init, page, __version__, rev)


class ExchangeCleanup(unittest.IsolatedAsyncioTestCase):
    async def test_request_timeout_kills_and_reaps_stdio_server(self):
        proc = Mock(returncode=None, wait=AsyncMock(return_value=1))
        with patch.object(smoke.asyncio, "create_subprocess_exec", return_value=proc), \
                patch.object(smoke.MCPClient, "request", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                await smoke.exchange(["console"], Path.cwd(), {}, MCP_VERSIONS[-1])
        proc.kill.assert_called_once_with()
        proc.wait.assert_awaited_once_with()
