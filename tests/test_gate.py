"""The gate against real throwaway git repos and real pytest subprocesses."""
from __future__ import annotations

import pytest
from conftest import BUGGY_CALC, FIXED_CALC, SELECTOR, TEST_CALC, FixtureRepo, MakeRepo, git

from testfirst_gate import Actor, GateConfig, PullRequest, Status, evaluate
from testfirst_gate.gate import fix_reasons
from testfirst_gate.runners import Outcome

BODY = f"Fix the sum.\n\nTest-First-Selector: {SELECTOR}\n"


def pr_for(
    repo: FixtureRepo,
    *,
    body: str = BODY,
    title: str = "fix: add returns the sum",
    labels: tuple[str, ...] = (),
    actor: Actor | None = None,
) -> PullRequest:
    return PullRequest(title, body, labels, repo.base, repo.head, actor)


# --- The five fixture cases from the brief -------------------------------------------


def test_red_on_base_green_on_head_passes(red_green_repo: FixtureRepo) -> None:
    result = evaluate(red_green_repo.path, pr_for(red_green_repo))

    assert result.status is Status.PASSED, result.summary
    assert result.exit_code == 0
    assert result.base_run.outcome is Outcome.FAILED
    assert result.head_run.outcome is Outcome.PASSED
    assert "red on base and green on head" in result.summary


def test_red_on_both_fails_and_names_the_head_half(red_red_repo: FixtureRepo) -> None:
    result = evaluate(red_red_repo.path, pr_for(red_red_repo))

    assert result.status is Status.FAILED
    assert result.exit_code == 1
    assert "the head half failed" in result.summary
    assert any(line.startswith("base half ok") for line in result.details)
    assert any(line.startswith("head half FAILED: the test fails on head") for line in result.details)


def test_green_on_both_fails_and_names_the_base_half(green_green_repo: FixtureRepo) -> None:
    result = evaluate(green_green_repo.path, pr_for(green_green_repo))

    assert result.status is Status.FAILED
    assert "the base half failed" in result.summary
    assert any("does not reproduce the bug" in line for line in result.details)
    assert any(line.startswith("head half ok") for line in result.details)


def test_missing_selector_fails_with_instructions(red_green_repo: FixtureRepo) -> None:
    result = evaluate(red_green_repo.path, pr_for(red_green_repo, body="Fixed it, trust me."))

    assert result.status is Status.FAILED
    assert "Test-First-Selector: <path>::<test>" in result.summary
    assert "test-first-skip" in result.summary
    assert result.base_run is None and result.head_run is None


def test_human_skip_label_skips_without_running_and_logs_who(red_green_repo: FixtureRepo) -> None:
    pr = pr_for(
        red_green_repo,
        body="No test can express this fix.",
        labels=("test-first-skip",),
        actor=Actor("maintainer-alice"),
    )

    result = evaluate(red_green_repo.path, pr)

    assert result.status is Status.SKIPPED
    assert result.exit_code == 0
    assert "SKIPPED" in result.summary
    assert "'test-first-skip' applied by @maintainer-alice" in result.summary
    assert result.base_run is None and result.head_run is None


# --- Skip label: only a verified human may use it -------------------------------------


@pytest.mark.parametrize(
    ("actor", "config", "reason"),
    [
        (Actor("copilot-swe-agent[bot]"), GateConfig(), "bot account"),
        (Actor("some-app", is_bot=True), GateConfig(), "bot account"),
        (Actor("Agent-Machine-User"), GateConfig(agent_actors=("agent-machine-user",)), "agent account"),
        (Actor("random-dev"), GateConfig(skip_label_allowed_actors=("lead",)), "not in the skip-label allow list"),
        (None, GateConfig(), "could not verify who applied it"),
    ],
)
def test_skip_label_from_non_human_or_unknown_actor_blocks(
    red_green_repo: FixtureRepo, actor: Actor | None, config: GateConfig, reason: str
) -> None:
    pr = pr_for(red_green_repo, labels=("test-first-skip",), actor=actor)

    result = evaluate(red_green_repo.path, pr, config)

    assert result.status is Status.FAILED
    assert reason in result.summary


def test_allow_listed_human_may_skip(red_green_repo: FixtureRepo) -> None:
    pr = pr_for(red_green_repo, labels=("test-first-skip",), actor=Actor("Lead"))

    result = evaluate(red_green_repo.path, pr, GateConfig(skip_label_allowed_actors=("lead",)))

    assert result.status is Status.SKIPPED


# --- Applicability --------------------------------------------------------------------


def test_non_fix_pr_is_not_applicable(red_green_repo: FixtureRepo) -> None:
    result = evaluate(red_green_repo.path, pr_for(red_green_repo, title="feat: new thing", body=""))

    assert result.status is Status.NOT_APPLICABLE
    assert result.exit_code == 0


def test_fix_triggers_title_label_and_paths() -> None:
    config = GateConfig(fix_labels=("bug",), fix_paths=("src/*.py",))

    assert fix_reasons(config, "fix(api): x", (), []) == ["title matches the fix title regex"]
    assert fix_reasons(config, "Fix!: breaking", (), []) != []
    assert fix_reasons(config, "chore: x", ("bug",), []) == ["label 'bug'"]
    assert fix_reasons(config, "chore: x", (), ["docs/a.md", "src/pkg/m.py"]) == [
        "changed file 'src/pkg/m.py' matches fix paths"
    ]
    assert fix_reasons(config, "fixture: x", ("feature",), ["docs/a.md"]) == []
    assert fix_reasons(GateConfig(fix_title_regex=""), "fix: x", (), []) == []


def test_invalid_title_regex_fails_closed(red_green_repo: FixtureRepo) -> None:
    result = evaluate(red_green_repo.path, pr_for(red_green_repo), GateConfig(fix_title_regex="fix("))

    assert result.status is Status.FAILED
    assert "regex" in result.summary


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), 3601])
def test_out_of_range_timeout_is_rejected(timeout: float) -> None:
    with pytest.raises(Exception, match="timeout"):
        GateConfig(timeout_seconds=timeout)


# --- Proof edge cases -----------------------------------------------------------------


def test_import_error_on_base_counts_as_red(make_repo: MakeRepo) -> None:
    repo = make_repo({"README.md": "x\n"}, {"calc.py": FIXED_CALC, "tests/test_calc.py": TEST_CALC})

    result = evaluate(repo.path, pr_for(repo))

    assert result.status is Status.PASSED, result.summary
    assert result.base_run.outcome is Outcome.ERROR
    assert any("Counted as red" in line for line in result.details)


def test_strict_base_rejects_an_error_on_base(make_repo: MakeRepo) -> None:
    repo = make_repo({"README.md": "x\n"}, {"calc.py": FIXED_CALC, "tests/test_calc.py": TEST_CALC})

    result = evaluate(repo.path, pr_for(repo), GateConfig(strict_base=True))

    assert result.status is Status.FAILED
    assert "the base half failed" in result.summary
    assert any("strict-base requires an assertion failure" in line for line in result.details)


def test_strict_base_still_passes_an_assertion_failure_on_base(red_green_repo: FixtureRepo) -> None:
    result = evaluate(red_green_repo.path, pr_for(red_green_repo), GateConfig(strict_base=True))

    assert result.status is Status.PASSED, result.summary


def test_selector_matching_no_test_fails_both_halves(red_green_repo: FixtureRepo) -> None:
    body = "Test-First-Selector: tests/test_calc.py::test_missing"

    result = evaluate(red_green_repo.path, pr_for(red_green_repo, body=body))

    assert result.status is Status.FAILED
    assert "both halves failed" in result.summary
    assert result.head_run.outcome is Outcome.NOT_FOUND


def test_selector_file_absent_on_head_fails(red_green_repo: FixtureRepo) -> None:
    body = "Test-First-Selector: tests/test_other.py::test_add"

    result = evaluate(red_green_repo.path, pr_for(red_green_repo, body=body))

    assert result.status is Status.FAILED
    assert "not a regular file on head" in result.summary


def test_skipped_test_on_head_is_not_green(make_repo: MakeRepo) -> None:
    skipped = "import pytest\nfrom calc import add\n\n\n@pytest.mark.skip\ndef test_add():\n    assert add(2, 3) == 5\n"
    repo = make_repo({"calc.py": BUGGY_CALC}, {"calc.py": FIXED_CALC, "tests/test_calc.py": skipped})

    result = evaluate(repo.path, pr_for(repo))

    assert result.status is Status.FAILED
    assert result.head_run.outcome is Outcome.SKIPPED
    assert "both halves failed" in result.summary


def test_parametrized_selector_runs_one_case(make_repo: MakeRepo) -> None:
    param_test = (
        "import pytest\nfrom calc import add\n\n\n"
        "@pytest.mark.parametrize('a, b, total', [(2, 3, 5), (0, 0, 0)])\n"
        "def test_add(a, b, total):\n    assert add(a, b) == total\n"
    )
    repo = make_repo({"calc.py": BUGGY_CALC}, {"calc.py": FIXED_CALC, "tests/test_calc.py": param_test})
    body = "Test-First-Selector: tests/test_calc.py::test_add[2-3-5]"

    result = evaluate(repo.path, pr_for(repo, body=body))

    assert result.status is Status.PASSED, result.summary
    assert "1 failed" in result.base_run.summary
    assert "1 passed" in result.head_run.summary


def test_timeout_kills_the_run(make_repo: MakeRepo) -> None:
    slow = "import time\nfrom calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n    time.sleep(60)\n"
    repo = make_repo({"calc.py": BUGGY_CALC}, {"calc.py": FIXED_CALC, "tests/test_calc.py": slow})

    result = evaluate(repo.path, pr_for(repo), GateConfig(timeout_seconds=3))

    assert result.status is Status.FAILED
    assert result.base_run.outcome is Outcome.FAILED
    assert result.head_run.outcome is Outcome.TIMEOUT
    assert "the head half failed" in result.summary


def test_missing_interpreter_blocks_cleanly(red_green_repo: FixtureRepo, tmp_path) -> None:
    from testfirst_gate.runners.pytest_runner import PytestRunner

    runner = PytestRunner(python=str(tmp_path / "no-such-python"))

    result = evaluate(red_green_repo.path, pr_for(red_green_repo), runner=runner)

    assert result.status is Status.FAILED
    assert "could not start" in result.summary


def test_unknown_commit_fails_with_fetch_hint(red_green_repo: FixtureRepo) -> None:
    pr = PullRequest("fix: x", BODY, (), "0" * 40, red_green_repo.head)

    result = evaluate(red_green_repo.path, pr)

    assert result.status is Status.FAILED
    assert "fetch-depth: 0" in result.summary


def test_symlinked_test_file_is_rejected(make_repo: MakeRepo) -> None:
    repo = make_repo({"calc.py": BUGGY_CALC}, {"calc.py": FIXED_CALC, "real_test.py": TEST_CALC})
    (repo.path / "tests").mkdir()
    (repo.path / "tests" / "test_calc.py").symlink_to("../real_test.py")
    git(repo.path, "add", "-A")
    git(repo.path, "commit", "-q", "-m", "fix: link")
    head = git(repo.path, "rev-parse", "HEAD")

    result = evaluate(repo.path, PullRequest("fix: x", BODY, (), repo.base, head))

    assert result.status is Status.FAILED
    assert "not a regular file" in result.summary


def test_test_process_does_not_see_tokens(make_repo: MakeRepo, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "fixture-not-a-secret")
    monkeypatch.setenv("PYTHONPATH", "/somewhere/else")
    probe = (
        "import os\nfrom calc import add\n\n\ndef test_add():\n"
        "    assert 'GITHUB_TOKEN' not in os.environ\n"
        "    assert '/somewhere/else' not in os.environ.get('PYTHONPATH', '')\n"
        "    assert add(2, 3) == 5\n"
    )
    repo = make_repo({"calc.py": BUGGY_CALC}, {"calc.py": FIXED_CALC, "tests/test_calc.py": probe})

    result = evaluate(repo.path, pr_for(repo))

    assert result.status is Status.PASSED, result.head_run.output_tail


def test_proof_leaves_the_checkout_untouched(red_green_repo: FixtureRepo) -> None:
    before = git(red_green_repo.path, "status", "--porcelain=v1", "--branch")

    evaluate(red_green_repo.path, pr_for(red_green_repo))

    assert git(red_green_repo.path, "status", "--porcelain=v1", "--branch") == before
    assert len(git(red_green_repo.path, "worktree", "list").splitlines()) == 1
