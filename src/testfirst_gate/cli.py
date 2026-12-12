from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from testfirst_gate import github
from testfirst_gate.config import DEFAULT_FIX_TITLE_REGEX, DEFAULT_SKIP_LABEL, GateConfig, GateError
from testfirst_gate.gate import Actor, GateResult, PullRequest, Status, evaluate


def _list(value: str | None) -> tuple[str, ...]:
    """Split a comma- or newline-separated action input."""
    if not value:
        return ()
    return tuple(item.strip() for item in value.replace("\n", ",").split(",") if item.strip())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="testfirst-gate",
        description="Prove that a fix PR's named test fails on base and passes on head.",
    )
    parser.add_argument("--repo", default=".", help="git repository with both commits")
    source = parser.add_argument_group("PR source: a GitHub event file, or explicit values")
    source.add_argument("--event", default=os.environ.get("GITHUB_EVENT_PATH"), help="event JSON path")
    source.add_argument("--base", help="base commit (explicit mode)")
    source.add_argument("--head", help="head commit (explicit mode)")
    source.add_argument("--title", default="", help="PR title (explicit mode)")
    source.add_argument("--body-file", help="file with the PR body (explicit mode)")
    source.add_argument("--labels", default="", help="comma-separated PR labels (explicit mode)")
    source.add_argument("--skip-label-actor", help="login that applied the skip label (explicit mode)")
    config = parser.add_argument_group("gate configuration")
    config.add_argument("--fix-title-regex", default=DEFAULT_FIX_TITLE_REGEX)
    config.add_argument("--fix-labels", default="")
    config.add_argument("--fix-paths", default="", help="comma-separated fnmatch globs; '*' also matches '/'")
    config.add_argument("--skip-label", default=DEFAULT_SKIP_LABEL)
    config.add_argument("--skip-label-allowed-actors", default="")
    config.add_argument("--agent-actors", default="", help="logins of agent accounts that are not [bot] accounts")
    config.add_argument("--runner", default="pytest")
    config.add_argument("--timeout", type=float, default=300.0, help="seconds per test run")
    config.add_argument(
        "--strict-base", action="store_true", help="require an assertion failure on base, not an error"
    )
    config.add_argument("--no-api", action="store_true", help="never call the GitHub API")
    return parser


def _config(args: argparse.Namespace) -> GateConfig:
    return GateConfig(
        fix_title_regex=args.fix_title_regex,
        fix_labels=_list(args.fix_labels),
        fix_paths=_list(args.fix_paths),
        skip_label=args.skip_label.strip(),
        skip_label_allowed_actors=_list(args.skip_label_allowed_actors),
        agent_actors=_list(args.agent_actors),
        runner=args.runner,
        timeout_seconds=args.timeout,
        strict_base=args.strict_base,
    )


def _pull_request(args: argparse.Namespace, config: GateConfig) -> PullRequest | GateResult:
    if args.base or args.head:
        if not (args.base and args.head):
            raise GateError("explicit mode needs both --base and --head")
        body = Path(args.body_file).read_text() if args.body_file else ""
        actor = Actor(args.skip_label_actor) if args.skip_label_actor else None
        return PullRequest(args.title, body, _list(args.labels), args.base, args.head, actor)
    if not args.event:
        raise GateError("pass --event (or set GITHUB_EVENT_PATH), or pass --base and --head")
    event = github.load_event(args.event)
    if "merge_group" in event and "pull_request" not in event:
        return GateResult(
            Status.NOT_APPLICABLE,
            "Test-First gate not applicable on merge_group: the proof ran on the pull_request event.",
        )
    token = os.environ.get("GITHUB_TOKEN", "")
    lookup = None
    if token and not args.no_api:
        api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com")
        lookup = github.api_label_actor_lookup(token, api_url)
    return github.pull_request_from_event(event, config, lookup)


def run(argv: list[str] | None = None) -> GateResult:
    args = build_parser().parse_args(argv)
    try:
        config = _config(args)
        source = _pull_request(args, config)
    except (GateError, OSError) as exc:
        return GateResult(Status.FAILED, f"Test-First gate blocked: {exc}")
    if isinstance(source, GateResult):
        return source
    return evaluate(args.repo, source, config)


def main(argv: list[str] | None = None) -> int:
    result = run(argv)
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    print(github.render_log(result, in_actions))
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(github.step_summary(result))
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
