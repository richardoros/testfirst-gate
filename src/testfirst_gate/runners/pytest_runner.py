from __future__ import annotations

import os
import re
import site
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from testfirst_gate.config import GateError
from testfirst_gate.runners.base import Outcome, RunResult, run_process, tail

# One pytest node id: a relative .py path, then one or more ::names. Every path
# segment starts with a letter, digit or underscore, so "..", "." and a leading
# "-" (an option) cannot appear. A parametrized id may end in one [...] holding
# letters, digits, "_", "." and "-".
_NODE_ID = re.compile(
    r"^(?P<path>[A-Za-z0-9_][A-Za-z0-9_.\-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.\-]*)*\.py)"
    r"(?P<names>(?:::[A-Za-z_][A-Za-z0-9_]*)+)(?P<param>\[[A-Za-z0-9_.\-]+\])?$"
)
_PASS_THROUGH_ENV = {
    "PATH",
    "LANG",
    "LANGUAGE",
    "TERM",
    "TZ",
    "PYTHONHASHSEED",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
    "SYSTEMROOT",
}
_NOT_FOUND_TEXT = re.compile(r"not found|no match in any of|no tests ran", re.IGNORECASE)


class PytestRunner:
    """Run one pytest node id with the interpreter that runs the gate."""

    name = "pytest"

    def __init__(self, python: str | None = None) -> None:
        self.python = python or sys.executable

    def validate_selector(self, selector: str) -> str:
        if not isinstance(selector, str) or not _NODE_ID.fullmatch(selector):
            raise GateError(
                f"selector {selector!r} is not a pytest node id like tests/test_x.py::test_name"
            )
        return selector

    def test_file(self, selector: str) -> str:
        return self.validate_selector(selector).split("::", 1)[0]

    def run(self, tree: Path, selector: str, *, timeout: float, scratch: Path) -> RunResult:
        self.validate_selector(selector)
        scratch.mkdir(parents=True, exist_ok=True)
        report = scratch / "junit.xml"
        command = [
            self.python,
            "-m",
            "pytest",
            selector,
            "-q",
            "-p",
            "no:cacheprovider",
            "--rootdir",
            str(tree),
            f"--junitxml={report}",
            "-o",
            "junit_family=xunit2",
        ]
        try:
            result = run_process(command, cwd=tree, env=_test_env(tree, scratch), timeout=timeout)
        except OSError as exc:
            raise GateError(f"could not start {self.python!r}: {exc}") from exc
        counts = _junit_counts(report)
        outcome = _classify(result.returncode, counts, result.timed_out, result.output)
        return RunResult(
            outcome=outcome,
            returncode=result.returncode,
            summary=_summary(result.returncode, counts, result.timed_out, timeout),
            output_tail=tail(result.output),
        )


def _test_env(tree: Path, scratch: Path) -> dict[str, str]:
    """Pass only harmless settings; tokens and the caller's PYTHONPATH stay out."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key in _PASS_THROUGH_ENV or key.startswith("LC_")
    }
    home = scratch / "home"
    temp = scratch / "tmp"
    home.mkdir(exist_ok=True)
    temp.mkdir(exist_ok=True)
    python_path = [str(tree)]
    if (tree / "src").is_dir():
        python_path.append(str(tree / "src"))
    env.update(
        {
            "CI": "true",
            "HOME": str(home),
            "TMPDIR": str(temp),
            "PYTHONDONTWRITEBYTECODE": "1",
            # HOME moves, so keep the user site where --user installs put pytest.
            "PYTHONUSERBASE": site.getuserbase(),
            "PYTHONPATH": os.pathsep.join(python_path),
        }
    )
    return env


def _junit_counts(report: Path) -> dict[str, int] | None:
    try:
        root = ET.parse(report).getroot()
    except (OSError, ET.ParseError):
        return None
    counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
    for case in root.iter("testcase"):
        tags = {child.tag for child in case}
        if "failure" in tags:
            counts["failed"] += 1
        elif "error" in tags:
            counts["error"] += 1
        elif "skipped" in tags:
            counts["skipped"] += 1
        else:
            counts["passed"] += 1
    return counts


def _classify(
    returncode: int | None, counts: dict[str, int] | None, timed_out: bool, output: str
) -> Outcome:
    if timed_out:
        return Outcome.TIMEOUT
    if counts and counts["failed"]:
        return Outcome.FAILED
    if counts and counts["error"]:
        # A module that fails to import makes a node id "not found" (exit 4), so the
        # collection error in the report outranks the exit code.
        return Outcome.ERROR
    if returncode in (4, 5):
        # 5: nothing collected. 4: usage error, which includes "not found: <node id>".
        return Outcome.NOT_FOUND if returncode == 5 or _NOT_FOUND_TEXT.search(output) else Outcome.ERROR
    if counts is None or returncode != 0:
        return Outcome.ERROR
    if counts["passed"]:
        return Outcome.PASSED
    if counts["skipped"]:
        return Outcome.SKIPPED
    return Outcome.NOT_FOUND


def _summary(
    returncode: int | None, counts: dict[str, int] | None, timed_out: bool, timeout: float
) -> str:
    if timed_out:
        return f"timed out after {timeout:g}s"
    if counts is None:
        return f"exit {returncode}, no test report"
    parts = [f"{value} {key}" for key, value in counts.items() if value]
    return f"exit {returncode}, " + (", ".join(parts) if parts else "no tests")
