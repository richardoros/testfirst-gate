from __future__ import annotations

from testfirst_gate.config import GateError
from testfirst_gate.runners.base import Outcome, Runner, RunResult
from testfirst_gate.runners.pytest_runner import PytestRunner

RUNNERS: dict[str, type] = {PytestRunner.name: PytestRunner}


def get_runner(name: str) -> Runner:
    try:
        return RUNNERS[name]()
    except KeyError:
        known = ", ".join(sorted(RUNNERS))
        raise GateError(f"unknown runner {name!r}; known runners: {known}") from None


__all__ = ["Outcome", "RUNNERS", "RunResult", "Runner", "get_runner"]
