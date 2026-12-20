"""Broker-scoped read-only CLI queries. Native caches are shared by all MCP clients."""
import asyncio
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import NamedTuple

from . import __version__
from .agy_cli import AgyCli, HEADLESS_CONTINUATION, resolve_agy, stable_since
from .errors import BridgeError
from .prompts import EFFORTS
from .security import private_dir


class Workers:
    """Run bounded blocking work off the broker loop, including under cancellation."""
    def __init__(self, *, max_workers=4, thread_name_prefix="agy-local-query"):
        self.pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=thread_name_prefix)
        self.pending = set()

    async def run(self, function, *args, **kwargs):
        future = asyncio.get_running_loop().run_in_executor(self.pool, partial(function, *args, **kwargs))
        self.pending.add(future)
        future.add_done_callback(self.pending.discard)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # The caller may own a repository reservation until its helper exits.
            await asyncio.shield(future)
            raise

    async def close(self):
        # Refuse new work and keep the loop available until all submitted calls finish.
        self.pool.shutdown(wait=False)
        if self.pending:
            await asyncio.wait(self.pending)
        self.pool.shutdown(wait=True)


class Executable(NamedTuple):
    path: str
    device: int
    inode: int
    size: int
    modified: int
    changed: int

    @classmethod
    def resolve(cls, config):
        try:
            path = resolve_agy(config.agy_binary)
            stat = os.stat(path)
        except OSError as exc:
            raise BridgeError("agy_not_found", "Cannot inspect the configured agy executable.") from exc
        return cls(path, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    def verify(self, config):
        if self != self.resolve(config):
            raise BridgeError("state_conflict", "The agy executable changed during this operation.",
                              next_steps=["Check agy_status before issuing a new operation."])


class NativeQueries:
    def __init__(self, config):
        self.config = config
        self.client = None
        self.executable = None
        self.installation = None
        self.lock = threading.Lock()

    def _client(self):
        # Resolve PATH and symlinks on every use. The account and model
        # caches belong to the same installation as its version and flags.
        try:
            executable = Executable.resolve(self.config)
        except BridgeError:
            self.executable = self.client = self.installation = None
            raise
        if executable != self.executable:
            scratch = self.config.state_dir / "scratch"
            private_dir(scratch)
            self.client = AgyCli(executable.path, scratch_dir=scratch)
            self.executable = executable
            self.installation = None
        return self.client

    def get_client(self):
        with self.lock:
            return self._client()

    def _probe(self, *, include_help=False):
        with self.lock:
            cli = self._client()
            if self.installation is None:
                version = cli.version()
                self.executable.verify(self.config)
                self.installation = {"agy_path": self.executable.path, "version": version["version"],
                                     "compatibility": version["compatibility"]["status"]}
            if include_help and "acp_available" not in self.installation:
                acp = cli.acp_help()
                self.executable.verify(self.config)
                self.installation.update(acp_available=acp["available"], acp_flags=acp["flags"])
            return self.executable, cli, dict(self.installation)

    def check_engine(self, engine, *, continuing=False):
        executable, _, info = self._probe()
        if engine == "headless" and continuing and not stable_since(info["version"], HEADLESS_CONTINUATION):
            raise BridgeError("unsafe_headless_continuation",
                              "This CLI cannot guarantee the identity of an existing headless conversation.",
                              next_steps=["Upgrade to a stable agy 1.5.20 or later and check agy_status.",
                                          "Use agy_resume with replay_history to inspect a closed task before continuing."])
        if info["compatibility"] == "unsupported":
            raise BridgeError("agy_unsupported", "A recognizable Antigravity CLI version of 1.5.0 or later is required.")
        return executable

    def status(self):
        executable, cli, installation = self._probe(include_help=True)
        sign_in = cli.sign_in_state()
        executable.verify(self.config)
        ready = installation["compatibility"] != "unsupported" and installation["acp_available"]
        return {**installation, "bridge_version": __version__, "agy_version": installation["version"],
                "installation_ready": ready, "signed_in": sign_in["signed_in"], "sign_in_reason": sign_in["reason"]}

    def query(self, name, cwd=None, refresh=False):
        cli = self.get_client()
        if refresh:
            cli.refresh(name)
        if name == "models":
            return {"models": cli.models(), "defaults": cli.defaults()}
        if name == "usage":
            return cli.usage()
        if name == "agents":
            return {"agents": cli.agents(cwd)}
        return {"skills": cli.skills(cwd)}

    def check_settings(self, model, effort, previously_offered):
        cli = self.get_client()
        offered = set(previously_offered)
        if model:
            for item in cli.models():
                slug = item["id"]
                offered.add(slug)
                base, _, level = slug.rpartition("-")
                if level in EFFORTS:
                    offered.add(base)
            if model in offered and effort is None:
                return
        defaults = cli.defaults()
        current = defaults["model"].get("id")
        if current:
            offered.add(current)
        if model and model not in offered:
            raise BridgeError("invalid_arguments", "Unknown Antigravity model", available_models=sorted(offered))
        levels = defaults["effort"].get("available", [])
        if effort and (model is None or model == current) and levels and effort not in levels:
            raise BridgeError("invalid_arguments", "Thinking level is unavailable for the default model", available_efforts=levels)
