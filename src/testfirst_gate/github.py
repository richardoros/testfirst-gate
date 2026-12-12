"""GitHub Actions glue: read the event, find who applied the skip label, report."""
from __future__ import annotations

import json
import secrets
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from testfirst_gate.config import GateConfig, GateError
from testfirst_gate.gate import Actor, GateResult, PullRequest, Status

ActorLookup = Callable[[str, int, str], "Actor | None"]
MAX_EVENT_PAGES = 10


def load_event(path: Path | str) -> dict[str, Any]:
    try:
        event = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise GateError(f"could not read the GitHub event file {path}: {exc}") from exc
    if not isinstance(event, dict):
        raise GateError("the GitHub event file does not hold a JSON object")
    return event


def _actor(user: dict[str, Any] | None, via_app: dict[str, Any] | None = None) -> Actor | None:
    if not user or not user.get("login"):
        return None
    return Actor(
        login=str(user["login"]),
        is_bot=user.get("type") == "Bot",
        via_app=str(via_app.get("slug") or via_app.get("name")) if via_app else None,
    )


def pull_request_from_event(
    event: dict[str, Any], config: GateConfig, lookup: ActorLookup | None = None
) -> PullRequest:
    """Build the gate input from a ``pull_request`` event payload.

    The payload is frozen when the event fires. Re-running an old workflow run
    replays its old payload, including the PR body as it was then.
    """
    pr = event.get("pull_request")
    if not isinstance(pr, dict):
        raise GateError("the event has no pull_request; run the gate on pull_request events")
    labels = tuple(str(label.get("name", "")) for label in pr.get("labels") or [])
    actor = None
    if config.skip_label and config.skip_label in labels:
        label_event = event.get("action") == "labeled" and (event.get("label") or {}).get("name") == config.skip_label
        if label_event:
            actor = _actor(event.get("sender"))
        elif lookup is not None:
            repository = (event.get("repository") or {}).get("full_name", "")
            actor = lookup(str(repository), int(pr.get("number", 0)), config.skip_label)
    return PullRequest(
        title=str(pr.get("title") or ""),
        body=str(pr.get("body") or ""),
        labels=labels,
        base=str((pr.get("base") or {}).get("sha") or ""),
        head=str((pr.get("head") or {}).get("sha") or ""),
        skip_label_actor=actor,
    )


def api_label_actor_lookup(
    token: str,
    api_url: str = "https://api.github.com",
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> ActorLookup:
    """Return a lookup that finds who last applied a label, from the issue events API."""

    def lookup(repository: str, number: int, label: str) -> Actor | None:
        if not repository or number <= 0:
            return None
        last: Actor | None = None
        for page in range(1, MAX_EVENT_PAGES + 1):
            url = f"{api_url}/repos/{repository}/issues/{number}/events?per_page=100&page={page}"
            request = urllib.request.Request(
                url,
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "testfirst-gate",
                },
            )
            try:
                with opener(request, timeout=20) as response:
                    events = json.loads(response.read().decode())
            except (urllib.error.URLError, OSError, ValueError):
                return None
            if not isinstance(events, list):
                return None
            for item in events:
                if item.get("event") == "labeled" and (item.get("label") or {}).get("name") == label:
                    last = _actor(item.get("actor"), item.get("performed_via_github_app"))
            if len(events) < 100:
                return last
        return None  # more history than the page cap: refuse to guess

    return lookup


def _escape_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def annotation(result: GateResult) -> str | None:
    """One workflow command so the checks page shows why the gate decided."""
    if result.status is Status.FAILED:
        return f"::error title=Test-First gate::{_escape_data(result.summary)}"
    if result.status is Status.SKIPPED:
        return f"::notice title=Test-First gate skipped by label::{_escape_data(result.summary)}"
    return None


def render_log(result: GateResult, in_actions: bool) -> str:
    lines = [result.summary, *(f"  {line}" for line in result.details)]
    runs = [("base", result.base_run), ("head", result.head_run)]
    if any(run for _, run in runs):
        # Test output comes from PR code; stop it from issuing workflow commands.
        token = secrets.token_hex(16)
        if in_actions:
            lines.append(f"::stop-commands::{token}")
        for name, run in runs:
            if run is not None:
                lines += [f"--- {name} run: {run.outcome.value} ({run.summary}) ---", run.output_tail.rstrip()]
        if in_actions:
            lines.append(f"::{token}::")
    note = annotation(result) if in_actions else None
    if note:
        lines.append(note)
    return "\n".join(lines)


def step_summary(result: GateResult) -> str:
    icon = {
        Status.PASSED: "PASSED",
        Status.FAILED: "FAILED",
        Status.SKIPPED: "SKIPPED (label)",
        Status.NOT_APPLICABLE: "not applicable",
    }[result.status]
    lines = [f"### Test-First gate: {icon}", "", result.summary, ""]
    lines += [f"- {line}" for line in result.details]
    return "\n".join(lines) + "\n"
