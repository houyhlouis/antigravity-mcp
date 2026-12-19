"""Distinguish repository comparisons from the agent's recorded file observations."""
import difflib
import hashlib
import io

from .errors import BridgeError
from .prompts import relative


def git_evidence(task, change):
    return {"source": "git", "engine": task["engine"],
            "coverage": {"scope": "workspace", "hunks": "git",
                         "verified_empty": not change["files"] and not change["truncated"]}}


def observed_name(root, value):
    if not isinstance(value, str):
        raise BridgeError("worktree_refused", "Cannot represent an unsafe native diff path")
    path = type(root)(value)
    try:
        return relative(root, path).as_posix()
    except BridgeError as exc:
        if path.is_absolute():
            # Tool reports can include files from an additional workspace.
            return None
        raise BridgeError("worktree_refused", "Cannot represent an unsafe native diff path") from exc


def observed_diff(root, engine, turn_id, observations, stat_only):
    edits = {}
    for edit in observations:
        name = observed_name(root, edit.get("path"))
        if name is None:
            continue
        old, new = edit.get("oldText"), edit.get("newText")
        if ((old is None and new is None) or (old is not None and not isinstance(old, str))
                or (new is not None and not isinstance(new, str))):
            # Never combine hunks across a path-only observation. Even a later
            # full edit cannot establish both endpoints of the selected scope.
            edits[name] = None
        elif name not in edits:
            edits[name] = (old, new)
        elif edits[name] is not None:
            edits[name] = (edits[name][0], new)

    backed = {name: pair for name, pair in edits.items() if pair is not None}
    paths_only = [name for name, pair in edits.items() if pair is None]
    scope = {"scope": "turn", "turn_id": turn_id} if turn_id else {"scope": "task"}
    if paths_only:
        hunks = "partial" if backed else "paths_only"
        warning = "Missing edit hunks. The patch and stat omit files listed in path_only_paths."
    elif backed:
        hunks = "observed"
        warning = "Only reported edits are shown. No Git comparison was made."
    else:
        hunks = "none"
        warning = "No in-scope edits were reported. An empty result cannot establish workspace state."
    # source is the legacy transport discriminator. engine identifies the task.
    return {**render_patch(backed, stat_only), "source": "acp", "engine": engine,
            "coverage": {**scope, "hunks": hunks, "verified_empty": False},
            "observed_paths": list(edits), "path_only_paths": paths_only, "warning": warning}


def patch_path(path):
    """Git's C quoting keeps tabs, newlines, spaces and literal quotes unambiguous."""
    if all(33 <= ord(c) < 127 and c not in '"\\' for c in path):
        return path
    return '"' + ''.join(chr(b) if 32 <= b < 127 and chr(b) not in '"\\' else f"\\{b:03o}"
                         for b in path.encode("utf-8")) + '"'


def render_patch(edits, stat_only):
    parts, files, stats = [], [], []
    size = 0
    for name, (old, new) in edits.items():
        if old == new:
            continue
        added = removed = 0
        left, right = patch_path("a/"+name), patch_path("b/"+name)
        header = f"diff --git {left} {right}\n"
        if old is None:
            header += "new file mode 100644\n"
        elif new is None:
            header += "deleted file mode 100644\n"
        size += len(header.encode())
        if size > 1 << 20:
            raise BridgeError("result_too_large", "Observed patch exceeds 1 MiB")
        if not stat_only:
            parts.append(header)
        lines = difflib.unified_diff(io.StringIO(old or "", newline="\n").readlines(),
                                     io.StringIO(new or "", newline="\n").readlines(),
                                     left if old is not None else "/dev/null",
                                     right if new is not None else "/dev/null")
        for index, line in enumerate(lines):
            if index >= 2:
                added += line.startswith("+")
                removed += line.startswith("-")
            if not line.endswith("\n"):
                line += "\n\\ No newline at end of file\n"
            size += len(line.encode())
            if size > 1 << 20:
                raise BridgeError("result_too_large", "Observed patch exceeds 1 MiB")
            if not stat_only:
                parts.append(line)
        files.append(name)
        stats.append(f"{name} | +{added} -{removed}\n")
    data = "".join(stats if stat_only else parts).encode()
    return {"files": files, "commits": [], "truncated": False, "sha256": hashlib.sha256(data).hexdigest(),
            **({"stat": data.decode()} if stat_only else {"patch": data})}
