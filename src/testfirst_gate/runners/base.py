from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Mapping, Protocol, Sequence

OUTPUT_TAIL_CHARS = 4000


class Outcome(str, Enum):
    PASSED = "passed"  # at least one test ran and every test that ran passed
    FAILED = "failed"  # at least one assertion failure
    ERROR = "error"  # the test could not run: import, collection or fixture error
    NOT_FOUND = "not_found"  # the selector matched no test
    SKIPPED = "skipped"  # the test was collected but skipped or xfailed
    TIMEOUT = "timeout"

    @property
    def is_red(self) -> bool:
        """A red result on base: the test fails or cannot run without the fix."""
        return self in (Outcome.FAILED, Outcome.ERROR)


@dataclass(frozen=True)
class RunResult:
    outcome: Outcome
    returncode: int | None
    summary: str
    output_tail: str


class Runner(Protocol):
    """A test framework adapter. Add a language by adding a runner."""

    name: str

    def validate_selector(self, selector: str) -> str:
        """Return the selector if it is safe and well formed; raise GateError if not."""
        ...

    def test_file(self, selector: str) -> str:
        """Return the repo-relative file that holds the selected test."""
        ...

    def run(self, tree: Path, selector: str, *, timeout: float, scratch: Path) -> RunResult:
        """Run one selector inside an exported tree."""
        ...


@dataclass(frozen=True)
class ProcessResult:
    returncode: int | None
    output: str
    timed_out: bool


def run_process(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
) -> ProcessResult:
    """Run one process group; on timeout kill the whole group, not just the leader."""
    process = subprocess.Popen(
        list(command),
        cwd=cwd,
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            output, _ = process.communicate(timeout=5)
            return ProcessResult(None, output or "", True)
        return ProcessResult(None, "", True)
    return ProcessResult(process.returncode, output, False)


def tail(text: str, limit: int = OUTPUT_TAIL_CHARS) -> str:
    return text if len(text) <= limit else "...\n" + text[-limit:]
