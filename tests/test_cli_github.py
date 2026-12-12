"""CLI and GitHub glue: event payloads, the label-actor lookup, log output, action.yml."""
from __future__ import annotations

import io
import json
import re
import urllib.error
from pathlib import Path

import pytest
from conftest import FIXED_CALC, SELECTOR, TEST_CALC, FixtureRepo

from testfirst_gate import cli, github
from testfirst_gate.config import DEFAULT_FIX_TITLE_REGEX, GateConfig
from testfirst_gate.gate import GateResult, Status
from testfirst_gate.runners import Outcome, RunResult

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def clean_actions_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GITHUB_TOKEN", "GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY", "GITHUB_EVENT_PATH"):
        monkeypatch.delenv(name, raising=False)


def write_event(
    tmp_path: Path,
    repo: FixtureRepo,
    *,
    action: str = "edited",
    body: str = f"Test-First-Selector: {SELECTOR}",
    labels: tuple[str, ...] = (),
    extra: dict | None = None,
) -> Path:
    event = {
        "action": action,
        "repository": {"full_name": "owner/repo"},
        "pull_request": {
            "number": 7,
            "title": "fix: add returns the sum",
            "body": body,
            "labels": [{"name": name} for name in labels],
            "base": {"sha": repo.base},
            "head": {"sha": repo.head},
        },
        **(extra or {}),
    }
    path = tmp_path / "event.json"
    path.write_text(json.dumps(event))
    return path


def test_edited_event_runs_the_proof(red_green_repo: FixtureRepo, tmp_path: Path, capsys) -> None:
    event = write_event(tmp_path, red_green_repo)

    code = cli.main(["--repo", str(red_green_repo.path), "--event", str(event)])

    assert code == 0
    assert "Test-First proof passed" in capsys.readouterr().out


def test_labeled_event_by_human_skips_and_logs(
    red_green_repo: FixtureRepo, tmp_path: Path, monkeypatch, capsys
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    event = write_event(
        tmp_path,
        red_green_repo,
        action="labeled",
        body="No test can express this fix.",
        labels=("test-first-skip",),
        extra={"label": {"name": "test-first-skip"}, "sender": {"login": "alice", "type": "User"}},
    )

    code = cli.main(["--repo", str(red_green_repo.path), "--event", str(event)])

    out = capsys.readouterr().out
    assert code == 0
    assert "::notice title=Test-First gate skipped by label::" in out
    assert "@alice" in out
    assert "SKIPPED (label)" in summary.read_text()


def test_labeled_event_by_bot_blocks_with_error_annotation(
    red_green_repo: FixtureRepo, tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    event = write_event(
        tmp_path,
        red_green_repo,
        action="labeled",
        labels=("test-first-skip",),
        extra={"label": {"name": "test-first-skip"}, "sender": {"login": "agent-app[bot]", "type": "Bot"}},
    )

    code = cli.main(["--repo", str(red_green_repo.path), "--event", str(event)])

    out = capsys.readouterr().out
    assert code == 1
    assert "::error title=Test-First gate::" in out
    assert "bot account @agent-app[bot]" in out


def test_skip_label_on_later_event_without_token_blocks(
    red_green_repo: FixtureRepo, tmp_path: Path, capsys
) -> None:
    event = write_event(tmp_path, red_green_repo, action="synchronize", labels=("test-first-skip",))

    code = cli.main(["--repo", str(red_green_repo.path), "--event", str(event)])

    assert code == 1
    assert "could not verify who applied it" in capsys.readouterr().out


def test_merge_group_event_is_not_applicable(tmp_path: Path, capsys) -> None:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"merge_group": {"head_sha": "abc"}}))

    assert cli.main(["--event", str(event)]) == 0
    assert "merge_group" in capsys.readouterr().out


def test_explicit_mode_runs_the_proof(red_green_repo: FixtureRepo, tmp_path: Path) -> None:
    body = tmp_path / "body.md"
    body.write_text(f"Test-First-Selector: {SELECTOR}\n")
    argv = ["--repo", str(red_green_repo.path), "--base", red_green_repo.base, "--head", red_green_repo.head]

    assert cli.main([*argv, "--title", "fix: sum", "--body-file", str(body)]) == 0


def test_strict_base_flag_fails_an_import_error_on_base(make_repo, tmp_path: Path, capsys) -> None:
    repo = make_repo({"README.md": "x\n"}, {"calc.py": FIXED_CALC, "tests/test_calc.py": TEST_CALC})
    body = tmp_path / "body.md"
    body.write_text(f"Test-First-Selector: {SELECTOR}\n")
    argv = ["--repo", str(repo.path), "--base", repo.base, "--head", repo.head]
    argv += ["--title", "fix: sum", "--body-file", str(body)]

    assert cli.main(argv) == 0
    capsys.readouterr()
    assert cli.main([*argv, "--strict-base"]) == 1
    assert "the base half failed" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--base", "abc"], "needs both --base and --head"),
        (["--timeout", "nan", "--base", "a", "--head", "b"], "timeout"),
        (["--timeout", "-5", "--base", "a", "--head", "b"], "timeout"),
        ([], "pass --event"),
        (["--event", "/nonexistent/event.json"], "could not read the GitHub event file"),
    ],
)
def test_bad_invocations_block(argv: list[str], message: str, capsys) -> None:
    assert cli.main(argv) == 1
    assert message in capsys.readouterr().out


class FakeResponse(io.BytesIO):
    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def fake_opener(pages: list[list[dict]], seen: list) -> object:
    def opener(request, timeout):
        seen.append(request)
        page = int(re.search(r"page=(\d+)$", request.full_url).group(1))
        return FakeResponse(json.dumps(pages[page - 1]).encode())

    return opener


def labeled(login: str, kind: str = "User", app: dict | None = None) -> dict:
    return {
        "event": "labeled",
        "label": {"name": "test-first-skip"},
        "actor": {"login": login, "type": kind},
        "performed_via_github_app": app,
    }


def test_api_lookup_takes_the_last_labeled_event_across_pages() -> None:
    page_one = [labeled("alice")] + [{"event": "commented"}] * 99
    page_two = [labeled("agent-app[bot]", "Bot")]
    seen: list = []
    lookup = github.api_label_actor_lookup("fixture-token", "https://api.example", fake_opener([page_one, page_two], seen))

    actor = lookup("owner/repo", 7, "test-first-skip")

    assert actor is not None and actor.login == "agent-app[bot]" and actor.is_bot
    assert [r.full_url.rsplit("page=", 1)[1] for r in seen] == ["1", "2"]
    assert seen[0].get_header("Authorization") == "Bearer fixture-token"
    assert seen[0].full_url.startswith("https://api.example/repos/owner/repo/issues/7/events")


def test_api_lookup_reports_the_app_a_human_acted_through() -> None:
    lookup = github.api_label_actor_lookup("t", opener=fake_opener([[labeled("bob", app={"slug": "some-app"})]], []))

    actor = lookup("owner/repo", 7, "test-first-skip")

    assert actor is not None and actor.via_app == "some-app" and not actor.is_bot


@pytest.mark.parametrize("repository, number", [("", 7), ("owner/repo", 0)])
def test_api_lookup_refuses_missing_identifiers(repository: str, number: int) -> None:
    lookup = github.api_label_actor_lookup("t", opener=fake_opener([[labeled("alice")]], []))

    assert lookup(repository, number, "test-first-skip") is None


def test_api_lookup_refuses_to_guess_past_the_page_cap() -> None:
    full_page = [labeled("alice")] + [{"event": "commented"}] * 99
    seen: list = []
    pages = [full_page] * (github.MAX_EVENT_PAGES + 1)
    lookup = github.api_label_actor_lookup("t", opener=fake_opener(pages, seen))

    assert lookup("owner/repo", 7, "test-first-skip") is None
    assert len(seen) == github.MAX_EVENT_PAGES


def test_api_lookup_fails_closed_on_network_error() -> None:
    def broken(request, timeout):
        raise urllib.error.URLError("offline")

    assert github.api_label_actor_lookup("t", opener=broken)("owner/repo", 7, "test-first-skip") is None


def test_api_lookup_ignores_other_labels_and_returns_none_when_never_applied() -> None:
    other = {**labeled("alice"), "label": {"name": "bug"}}
    lookup = github.api_label_actor_lookup("t", opener=fake_opener([[other]], []))

    assert lookup("owner/repo", 7, "test-first-skip") is None


def test_event_without_pull_request_is_rejected() -> None:
    with pytest.raises(Exception, match="no pull_request"):
        github.pull_request_from_event({"action": "push"}, GateConfig())


def test_log_fences_test_output_from_workflow_commands() -> None:
    run = RunResult(Outcome.FAILED, 1, "exit 1, 1 failed", "::error::forged by PR code\n")
    result = GateResult(Status.FAILED, "Test-First proof failed: x", ["d"], "s", run, None)

    log = github.render_log(result, in_actions=True).splitlines()

    start = next(i for i, line in enumerate(log) if line.startswith("::stop-commands::"))
    token = log[start].split("::")[2]
    end = log.index(f"::{token}::")
    assert start < log.index("::error::forged by PR code") < end
    assert log[-1].startswith("::error title=Test-First gate::")


def test_annotation_escapes_newlines_and_percent() -> None:
    result = GateResult(Status.FAILED, "50% done\nsecond line")

    assert github.annotation(result) == "::error title=Test-First gate::50%25 done%0Asecond line"


def test_action_inputs_all_reach_the_cli() -> None:
    yaml = pytest.importorskip("yaml")
    action = yaml.safe_load((ROOT / "action.yml").read_text())
    step = action["runs"]["steps"][0]
    env_refs = set(re.findall(r"inputs\.([a-z-]+)", json.dumps(step["env"])))

    assert env_refs == set(action["inputs"])
    assert action["inputs"]["fix-title-regex"]["default"] == DEFAULT_FIX_TITLE_REGEX
    assert "${{" not in step["run"]
    flags = set(re.findall(r"(--[a-z-]+)", step["run"]))
    parser_flags = {opt for a in cli.build_parser()._actions for opt in a.option_strings}
    assert flags <= parser_flags
