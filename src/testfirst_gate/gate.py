"""The gate decision: applicability, skip label, selector, then the base/head proof."""
from __future__ import annotations

import fnmatch
import re
import tempfile
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from testfirst_gate import gitops
from testfirst_gate.config import GateConfig, GateError
from testfirst_gate.runners import Outcome, Runner, RunResult, get_runner
from testfirst_gate.selector import DECLARATION_KEY, extract_selector


class Status(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_APPLICABLE = "not_applicable"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class Actor:
    """Who applied the skip label. ``via_app`` names a GitHub App acting for a user."""

    login: str
    is_bot: bool = False
    via_app: str | None = None


@dataclass(frozen=True)
class PullRequest:
    title: str
    body: str
    labels: tuple[str, ...]
    base: str
    head: str
    skip_label_actor: Actor | None = None


@dataclass
class GateResult:
    status: Status
    summary: str
    details: list[str] = field(default_factory=list)
    selector: str | None = None
    base_run: RunResult | None = None
    head_run: RunResult | None = None

    @property
    def exit_code(self) -> int:
        return 1 if self.status is Status.FAILED else 0


def fix_reasons(config: GateConfig, title: str, labels: tuple[str, ...], changed: list[str]) -> list[str]:
    """Return why the PR counts as a fix; an empty list means it does not."""
    reasons: list[str] = []
    if config.fix_title_regex:
        try:
            matched = re.search(config.fix_title_regex, title or "")
        except re.error as exc:
            raise GateError(f"fix title regex {config.fix_title_regex!r} is invalid: {exc}") from exc
        if matched:
            reasons.append("title matches the fix title regex")
    for label in config.fix_labels:
        if label in labels:
            reasons.append(f"label {label!r}")
    for path in changed:
        if any(fnmatch.fnmatchcase(path, pattern) for pattern in config.fix_paths):
            reasons.append(f"changed file {path!r} matches fix paths")
            break
    return reasons


def skip_label_verdict(config: GateConfig, actor: Actor | None) -> tuple[bool, str]:
    """Allow the skip label only when a human outside the agent list applied it."""
    label = config.skip_label
    if actor is None:
        return False, f"label {label!r} is present but the gate could not verify who applied it"
    who = f"@{actor.login}" + (f" via app {actor.via_app!r}" if actor.via_app else "")
    if actor.is_bot or actor.login.lower().endswith("[bot]"):
        return False, f"label {label!r} was applied by bot account {who}; only a human may skip the gate"
    agents = {name.lower() for name in config.agent_actors}
    if actor.login.lower() in agents:
        return False, f"label {label!r} was applied by agent account {who}; only a human may skip the gate"
    allowed = {name.lower() for name in config.skip_label_allowed_actors}
    if allowed and actor.login.lower() not in allowed:
        return False, f"label {label!r} was applied by {who}, who is not in the skip-label allow list"
    return True, f"label {label!r} applied by {who}"


def evaluate(
    repo: Path | str,
    pr: PullRequest,
    config: GateConfig | None = None,
    runner: Runner | None = None,
) -> GateResult:
    """Decide the gate for one PR. Never raises for a bad declaration; it fails instead."""
    config = config or GateConfig()
    try:
        return _evaluate(Path(repo).resolve(), pr, config, runner or get_runner(config.runner))
    except GateError as exc:
        return GateResult(Status.FAILED, f"Test-First gate blocked: {exc}")


def _evaluate(repo: Path, pr: PullRequest, config: GateConfig, runner: Runner) -> GateResult:
    base = gitops.resolve_commit(repo, pr.base, "base")
    head = gitops.resolve_commit(repo, pr.head, "head")
    reasons = fix_reasons(config, pr.title, pr.labels, gitops.changed_files(repo, base, head))
    if not reasons:
        return GateResult(
            Status.NOT_APPLICABLE,
            "Test-First gate not applicable: no fix trigger matched (title, labels, paths).",
        )
    applies = "Applies because: " + "; ".join(reasons) + "."

    if config.skip_label and config.skip_label in pr.labels:
        allowed, message = skip_label_verdict(config, pr.skip_label_actor)
        if allowed:
            return GateResult(
                Status.SKIPPED,
                f"Test-First gate SKIPPED: {message}. No red/green proof ran for this PR.",
                [applies],
            )
        return GateResult(Status.FAILED, f"Test-First gate blocked: {message}.", [applies])

    selector = extract_selector(pr.body)
    if selector is None:
        raise GateError(
            f"this fix PR has no '{DECLARATION_KEY}: <path>::<test>' line in its body. "
            f"{applies} If no test can express the fix, a human may add the "
            f"{config.skip_label!r} label."
        )
    selector = runner.validate_selector(selector)
    test_file = runner.test_file(selector)
    if not gitops.is_regular_file(repo, head, test_file):
        raise GateError(f"{test_file} is not a regular file on head {head[:12]}")

    with tempfile.TemporaryDirectory(prefix="testfirst-gate-") as temp:
        root = Path(temp)
        base_tree, head_tree = root / "base", root / "head"
        gitops.export_tree(repo, base, base_tree, root)
        gitops.export_tree(repo, head, head_tree, root)
        # Base keeps its own code but gets the head's version of the test file.
        gitops.overlay_file(repo, head, test_file, base_tree)
        base_run = runner.run(base_tree, selector, timeout=config.timeout_seconds, scratch=root / "base-run")
        head_run = runner.run(head_tree, selector, timeout=config.timeout_seconds, scratch=root / "head-run")
    return _verdict(selector, base, head, base_run, head_run, applies, config.strict_base)


_BASE_PROBLEM = {
    Outcome.PASSED: "the test passed on base, so it does not reproduce the bug this PR claims to fix",
    Outcome.SKIPPED: "the test was skipped on base, so it proves nothing",
    Outcome.NOT_FOUND: "the selector matched no test on base",
    Outcome.TIMEOUT: "the test timed out on base",
}
_HEAD_PROBLEM = {
    Outcome.FAILED: "the test fails on head, so the fix does not work",
    Outcome.ERROR: "the test could not run on head (import, collection or fixture error)",
    Outcome.SKIPPED: "the test was skipped on head, so it proves nothing",
    Outcome.NOT_FOUND: "the selector matched no test on head",
    Outcome.TIMEOUT: "the test timed out on head",
}


def _verdict(
    selector: str, base: str, head: str, base_run: RunResult, head_run: RunResult, applies: str,
    strict_base: bool = False,
) -> GateResult:
    strict_error = strict_base and base_run.outcome is Outcome.ERROR
    base_ok = base_run.outcome.is_red and not strict_error
    head_ok = head_run.outcome is Outcome.PASSED
    details = [applies]
    if base_ok:
        note = (
            " Counted as red; check the log that the error is the bug, not a missing helper."
            if base_run.outcome is Outcome.ERROR
            else ""
        )
        details.append(f"base half ok: red on base {base[:12]} ({base_run.outcome.value}; {base_run.summary}).{note}")
    elif strict_error:
        details.append(
            "base half FAILED: the test errored on base (import, collection or fixture error), "
            f"and strict-base requires an assertion failure ({base_run.summary})."
        )
    else:
        details.append(f"base half FAILED: {_BASE_PROBLEM[base_run.outcome]} ({base_run.summary}).")
    if head_ok:
        details.append(f"head half ok: green on head {head[:12]} ({head_run.summary}).")
    else:
        details.append(f"head half FAILED: {_HEAD_PROBLEM[head_run.outcome]} ({head_run.summary}).")

    if base_ok and head_ok:
        summary = f"Test-First proof passed: {selector} is red on base and green on head."
        status = Status.PASSED
    else:
        failed = [half for half, ok in (("base", base_ok), ("head", head_ok)) if not ok]
        which = "both halves" if len(failed) == 2 else f"the {failed[0]} half"
        summary = f"Test-First proof failed: {which} failed for {selector}."
        status = Status.FAILED
    return GateResult(status, summary, details, selector, base_run, head_run)
