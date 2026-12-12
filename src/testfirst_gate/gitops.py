"""The few git reads the gate needs. None of them change the caller's checkout."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path, PurePosixPath

from testfirst_gate.config import GateError

GIT_TIMEOUT_SECONDS = 120
_REGULAR_FILE_MODES = {"100644", "100755"}


def git(repo: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=repo,
            env={**os.environ, **(env or {})},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GateError(f"git {args[0]} could not run: {exc}") from exc


def _checked(repo: Path, *args: str, env: dict[str, str] | None = None) -> bytes:
    result = git(repo, *args, env=env)
    if result.returncode:
        message = result.stderr.decode(errors="replace").strip()
        raise GateError(f"git {args[0]} failed: {message}")
    return result.stdout


def resolve_commit(repo: Path, revision: str, role: str) -> str:
    if not revision or revision.startswith("-"):
        raise GateError(f"{role} commit is missing or malformed: {revision!r}")
    result = git(repo, "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}")
    if result.returncode:
        raise GateError(
            f"{role} commit {revision!r} is not in the repository; fetch full history "
            "(actions/checkout with fetch-depth: 0)"
        )
    return result.stdout.decode().strip()


def changed_files(repo: Path, base: str, head: str) -> list[str]:
    output = _checked(repo, "diff", "--name-only", "-z", f"{base}...{head}")
    return [name for name in output.decode(errors="replace").split("\0") if name]


def file_mode(repo: Path, revision: str, path: str) -> str | None:
    """Return the git mode of path at revision, or None when it is absent."""
    output = _checked(repo, "ls-tree", "-z", revision, "--", path).decode(errors="replace")
    for entry in output.split("\0"):
        meta, _, name = entry.partition("\t")
        if name == path:
            return meta.split(" ", 1)[0]
    return None


def is_regular_file(repo: Path, revision: str, path: str) -> bool:
    return file_mode(repo, revision, path) in _REGULAR_FILE_MODES


def export_tree(repo: Path, revision: str, destination: Path, scratch: Path) -> None:
    """Write the files of one commit into destination.

    A private index keeps the caller's index and worktree list untouched. Unlike
    ``git archive``, this ignores ``export-ignore`` attributes, so tests are kept.
    """
    destination.mkdir(parents=True)
    index = {"GIT_INDEX_FILE": str(scratch / f"index-{revision[:12]}")}
    _checked(repo, "read-tree", revision, env=index)
    _checked(repo, "checkout-index", "--all", "--force", f"--prefix={destination}{os.sep}", env=index)


def overlay_file(repo: Path, revision: str, path: str, tree: Path) -> None:
    """Copy one regular file from revision into tree, never through a symlink."""
    relative = PurePosixPath(path)
    if relative.is_absolute() or any(part in ("", ".", "..") for part in relative.parts):
        raise GateError(f"overlay path is unsafe: {path!r}")
    if not is_regular_file(repo, revision, path):
        raise GateError(f"{path} is not a regular file at {revision[:12]}")
    current = tree
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise GateError(f"overlay parent is a symlink or a file in the base tree: {current}")
    target = tree.joinpath(*relative.parts)
    if target.is_symlink() or target.is_dir():
        raise GateError(f"overlay target is a symlink or a directory in the base tree: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_checked(repo, "cat-file", "blob", f"{revision}:{path}"))
