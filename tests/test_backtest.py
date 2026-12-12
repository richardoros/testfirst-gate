"""Backtest: replay merged fix PRs through the gate and classify each one."""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import BUGGY_CALC, FIXED_CALC, TEST_CALC, FixtureRepo, MakeRepo
from testfirst_gate.backtest import (
    FixPR,
    Verdict,
    backtest_pr,
    candidate_tests,
    main,
    netless_python,
    parse_pr_list,
    summarize,
)
from testfirst_gate.runners.pytest_runner import PytestRunner

GLOBS = ("test_*.py", "*_test.py")
OLD_TEST = "from calc import add\n\n\ndef test_old():\n    assert add(1, 1) == 2 or True\n"


def _pr(repo: FixtureRepo, title: str = "fix: add returns the sum", number: int = 7) -> FixPR:
    return FixPR(number=number, title=title, merged_at="2026-12-01T00:00:00Z", merge_commit=repo.head)


def _backtest(repo: FixtureRepo, **kwargs: object):
    options = {"runner": PytestRunner(), "globs": GLOBS, "max_candidates": 3, "timeout": 60.0}
    options.update(kwargs)
    return backtest_pr(repo.path, _pr(repo), **options)


# --- candidate_tests ---------------------------------------------------------


def test_a_new_test_function_is_a_candidate(make_repo: MakeRepo) -> None:
    repo = make_repo(
        {"calc.py": BUGGY_CALC, "tests/test_calc.py": OLD_TEST},
        {"calc.py": FIXED_CALC, "tests/test_calc.py": OLD_TEST + "\n\ndef test_add():\n    assert add(2, 3) == 5\n"},
    )
    assert candidate_tests(repo.path, repo.base, repo.head, GLOBS) == ["tests/test_calc.py::test_add"]


def test_new_tests_come_before_changed_tests(make_repo: MakeRepo) -> None:
    changed_old = OLD_TEST.replace("or True", "")
    repo = make_repo(
        {"calc.py": BUGGY_CALC, "tests/test_calc.py": OLD_TEST},
        {"tests/test_calc.py": changed_old + "\n\ndef test_new():\n    assert add(0, 0) == 0\n"},
    )
    assert candidate_tests(repo.path, repo.base, repo.head, GLOBS) == [
        "tests/test_calc.py::test_new",
        "tests/test_calc.py::test_old",
    ]


def test_a_method_in_a_test_class_gets_the_class_in_its_node_id(make_repo: MakeRepo) -> None:
    source = "from calc import add\n\n\nclass TestCalc:\n    def test_add(self):\n        assert add(2, 3) == 5\n"
    repo = make_repo({"calc.py": BUGGY_CALC}, {"tests/test_calc.py": source})
    assert candidate_tests(repo.path, repo.base, repo.head, GLOBS) == ["tests/test_calc.py::TestCalc::test_add"]


def test_a_helper_change_in_a_test_file_is_not_a_candidate(make_repo: MakeRepo) -> None:
    base_test = "def helper():\n    return 1\n\n\ndef test_one():\n    assert helper() == 1\n"
    repo = make_repo({"tests/test_x.py": base_test}, {"tests/test_x.py": base_test.replace("return 1", "return 2 - 1")})
    assert candidate_tests(repo.path, repo.base, repo.head, GLOBS) == []
    assert _backtest(repo).verdict is Verdict.NO_CANDIDATE


def test_an_unparseable_head_test_file_is_skipped(make_repo: MakeRepo) -> None:
    repo = make_repo({"calc.py": BUGGY_CALC}, {"tests/test_calc.py": "def test_add(:\n"})
    assert candidate_tests(repo.path, repo.base, repo.head, GLOBS) == []


def test_files_outside_the_globs_are_ignored_and_globs_are_configurable(make_repo: MakeRepo) -> None:
    repo = make_repo({"calc.py": BUGGY_CALC}, {"tests/BUG_calc.py": TEST_CALC, "tests/helpers.py": TEST_CALC})
    assert candidate_tests(repo.path, repo.base, repo.head, GLOBS) == []
    assert candidate_tests(repo.path, repo.base, repo.head, ("BUG_*.py",)) == ["tests/BUG_calc.py::test_add"]


# --- backtest_pr verdicts ------------------------------------------------------


def test_red_on_base_and_green_on_head_is_proven(red_green_repo: FixtureRepo) -> None:
    result = _backtest(red_green_repo)
    assert result.verdict is Verdict.PROVEN
    assert [(run.base, run.head) for run in result.runs] == [("failed", "passed")]


def test_green_on_both_is_vacuous(green_green_repo: FixtureRepo) -> None:
    assert _backtest(green_green_repo).verdict is Verdict.VACUOUS


def test_red_on_head_is_not_green_on_head(red_red_repo: FixtureRepo) -> None:
    assert _backtest(red_red_repo).verdict is Verdict.NOT_GREEN_ON_HEAD


def test_an_import_error_on_base_is_proven_by_error(make_repo: MakeRepo) -> None:
    test_mul = "from mathx import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"
    repo = make_repo({"calc.py": FIXED_CALC}, {"mathx.py": "def mul(a, b):\n    return a * b\n", "tests/test_mul.py": test_mul})
    result = _backtest(repo)
    assert result.verdict is Verdict.PROVEN_BY_ERROR
    assert [(run.base, run.head) for run in result.runs] == [("error", "passed")]


def test_no_test_change_and_other_language_tests(make_repo: MakeRepo) -> None:
    plain = make_repo({"calc.py": BUGGY_CALC}, {"calc.py": FIXED_CALC})
    assert _backtest(plain).verdict is Verdict.NO_TEST_CHANGE
    js = make_repo({"calc.py": BUGGY_CALC}, {"calc.py": FIXED_CALC, "web/calc.test.ts": "test('x', () => {})\n"})
    assert _backtest(js).verdict is Verdict.OTHER_TESTS_ONLY


def test_a_missing_merge_commit_is_reported(red_green_repo: FixtureRepo) -> None:
    pr = FixPR(number=9, title="fix: gone", merged_at="2026-12-01T00:00:00Z", merge_commit="0" * 40)
    result = backtest_pr(red_green_repo.path, pr, runner=PytestRunner(), globs=GLOBS, max_candidates=3, timeout=60.0)
    assert result.verdict is Verdict.MISSING_COMMIT
    empty = FixPR(number=10, title="fix: no merge commit", merged_at="2026-12-01T00:00:00Z", merge_commit="")
    assert backtest_pr(red_green_repo.path, empty, runner=PytestRunner(), globs=GLOBS, max_candidates=3, timeout=60.0).verdict is Verdict.MISSING_COMMIT


def test_the_first_proving_test_stops_the_search_and_the_cap_is_respected(make_repo: MakeRepo) -> None:
    tests = (
        "from calc import add\n\n\ndef test_a():\n    assert add(0, 0) == 0\n\n\n"
        "def test_b():\n    assert add(2, 3) == 5\n\n\ndef test_c():\n    assert add(1, 2) == 3\n"
    )
    repo = make_repo({"calc.py": BUGGY_CALC}, {"calc.py": FIXED_CALC, "tests/test_calc.py": tests})
    full = _backtest(repo)
    assert full.verdict is Verdict.PROVEN
    assert [run.selector for run in full.runs] == ["tests/test_calc.py::test_a", "tests/test_calc.py::test_b"]
    assert full.candidates_total == 3
    capped = _backtest(repo, max_candidates=1)
    assert capped.verdict is Verdict.VACUOUS
    assert len(capped.runs) == 1


# --- PR list, summary, CLI -----------------------------------------------------


def test_parse_pr_list_keeps_fix_prs_newest_first() -> None:
    text = json.dumps(
        [
            {"number": 1, "title": "fix: old", "mergedAt": "2026-01-01T00:00:00Z", "mergeCommit": {"oid": "a" * 40}},
            {"number": 2, "title": "feat: new thing", "mergedAt": "2026-03-01T00:00:00Z", "mergeCommit": {"oid": "b" * 40}},
            {"number": 3, "title": "fix(api): newer", "mergedAt": "2026-02-01T00:00:00Z", "mergeCommit": None},
        ]
    )
    prs = parse_pr_list(text, r"(?i)^fix(\([^)]*\))?!?:\s")
    assert [(pr.number, pr.merge_commit) for pr in prs] == [(3, ""), (1, "a" * 40)]


def test_summary_counts_verdicts_and_leaves_out_titles(red_green_repo: FixtureRepo, green_green_repo: FixtureRepo) -> None:
    results = [_backtest(red_green_repo), _backtest(green_green_repo)]
    text = summarize(results)
    assert "| proven | 1 | 50% |" in text
    assert "| vacuous | 1 | 50% |" in text
    assert "add returns the sum" not in text


def _unshare_net_available() -> bool:
    if shutil.which("unshare") is None:
        return False
    try:
        return (
            subprocess.run(
                ["unshare", "-rn", "true"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode
            == 0
        )
    except OSError:
        return False


@pytest.mark.skipif(not _unshare_net_available(), reason="needs util-linux unshare with unprivileged userns")
def test_netless_python_blocks_connections_to_host_services(make_repo: MakeRepo, tmp_path: Path) -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    probe = f"import socket\n\n\ndef test_reach_host():\n    socket.create_connection(('127.0.0.1', {port}), timeout=2).close()\n"
    repo = make_repo({"calc.py": FIXED_CALC}, {"tests/test_net.py": probe})
    try:
        open_run = _backtest(repo)
        closed_run = _backtest(repo, runner=PytestRunner(python=str(netless_python(sys.executable, tmp_path))))
    finally:
        listener.close()
    assert [(run.base, run.head) for run in open_run.runs] == [("passed", "passed")]
    assert [(run.base, run.head) for run in closed_run.runs] == [("failed", "failed")]


def test_cli_writes_results_and_resumes_without_rerunning(red_green_repo: FixtureRepo, tmp_path: Path) -> None:
    pr_json = tmp_path / "prs.json"
    pr_json.write_text(
        json.dumps(
            [{"number": 5, "title": "fix: add", "mergedAt": "2026-12-01T00:00:00Z", "mergeCommit": {"oid": red_green_repo.head}}]
        )
    )
    out = tmp_path / "out"
    argv = ["--repo", str(red_green_repo.path), "--pr-json", str(pr_json), "--out", str(out), "--allow-network"]
    assert main(argv) == 0
    assert main(argv) == 0
    lines = (out / "results.jsonl").read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["verdict"] == "proven"
    assert "| proven | 1 | 100% |" in (out / "summary.md").read_text()


# --- review findings (fresh verifier, 2026-12-12) ------------------------------


def test_a_renamed_test_file_does_not_crowd_out_the_changed_test(make_repo: MakeRepo) -> None:
    old = "".join(f"def test_x{i}():\n    assert True\n\n\n" for i in range(3))
    loose = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) is not None\n"
    repo = make_repo(
        {"calc.py": BUGGY_CALC, "tests/test_old.py": old, "tests/test_calc.py": loose},
        {"calc.py": FIXED_CALC, "tests/test_old.py": None, "tests/unit/test_old.py": old, "tests/test_calc.py": TEST_CALC},
    )
    assert candidate_tests(repo.path, repo.base, repo.head, GLOBS) == ["tests/test_calc.py::test_add"]
    assert _backtest(repo).verdict is Verdict.PROVEN


def test_unittest_testcase_subclasses_are_candidates(make_repo: MakeRepo) -> None:
    source = (
        "import unittest\n\nfrom calc import add\n\n\nclass CalcTests(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
    )
    repo = make_repo({"calc.py": BUGGY_CALC}, {"calc.py": FIXED_CALC, "tests/test_calc.py": source})
    assert candidate_tests(repo.path, repo.base, repo.head, GLOBS) == ["tests/test_calc.py::CalcTests::test_add"]
    assert _backtest(repo).verdict is Verdict.PROVEN


def test_fixtures_named_like_tests_are_not_candidates_but_async_tests_are(make_repo: MakeRepo) -> None:
    source = (
        "import pytest\n\n\n@pytest.fixture\ndef test_value():\n    return 1\n\n\n"
        "@pytest.fixture()\ndef test_other():\n    return 2\n\n\nasync def test_async():\n    assert True\n"
    )
    repo = make_repo({"calc.py": FIXED_CALC}, {"tests/test_x.py": source})
    assert candidate_tests(repo.path, repo.base, repo.head, GLOBS) == ["tests/test_x.py::test_async"]


def test_a_skipped_test_on_head_is_inconclusive(make_repo: MakeRepo) -> None:
    source = "import pytest\n\n\n@pytest.mark.skip(reason='later')\ndef test_add():\n    assert False\n"
    repo = make_repo({"calc.py": FIXED_CALC}, {"tests/test_calc.py": source})
    assert _backtest(repo).verdict is Verdict.INCONCLUSIVE


ERROR_ON_BASE_TESTS = (
    "from calc import add\n\n\ndef test_a():\n    assert add(0, 0) == 0\n\n\n"
    "def test_b(newfix):\n    assert newfix == 1\n\n\ndef test_c():\n    assert add(2, 3) == 5\n"
)


def test_error_on_base_outranks_vacuous_and_the_search_goes_on_to_an_assertion(make_repo: MakeRepo) -> None:
    # test_a is vacuous, test_b errors on base (its fixture is new), test_c fails on base by assertion.
    repo = make_repo(
        {"calc.py": BUGGY_CALC},
        {
            "calc.py": FIXED_CALC,
            "tests/conftest.py": "import pytest\n\n\n@pytest.fixture\ndef newfix():\n    return 1\n",
            "tests/test_calc.py": ERROR_ON_BASE_TESTS,
        },
    )
    two = _backtest(repo, max_candidates=2)
    assert [(run.base, run.head) for run in two.runs] == [("passed", "passed"), ("error", "passed")]
    assert two.verdict is Verdict.PROVEN_BY_ERROR
    three = _backtest(repo)
    assert [(run.base, run.head) for run in three.runs] == [("passed", "passed"), ("error", "passed"), ("failed", "passed")]
    assert three.verdict is Verdict.PROVEN


def test_summary_leaves_out_test_names(red_green_repo: FixtureRepo) -> None:
    text = summarize([_backtest(red_green_repo)])
    assert "test_add" not in text and "test_calc" not in text


def _pr_json(tmp_path: Path, repo: FixtureRepo, numbers: list[int]) -> Path:
    path = tmp_path / "prs.json"
    path.write_text(
        json.dumps(
            [{"number": n, "title": "fix: add", "mergedAt": "2026-12-01T00:00:00Z", "mergeCommit": {"oid": repo.head}} for n in numbers]
        )
    )
    return path


@pytest.mark.skipif(not _unshare_net_available(), reason="needs util-linux unshare with unprivileged userns")
def test_cli_isolates_the_network_by_default_with_loopback_up(make_repo: MakeRepo, tmp_path: Path) -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    probe = (
        "import socket\n\n\n"
        f"def test_reach_host():\n    socket.create_connection(('127.0.0.1', {port}), timeout=2).close()\n\n\n"
        "def test_loopback():\n    s = socket.socket()\n    s.bind(('127.0.0.1', 0))\n    s.listen()\n"
        "    socket.create_connection(s.getsockname(), timeout=2).close()\n"
    )
    repo = make_repo({"calc.py": FIXED_CALC}, {"tests/test_net.py": probe})
    out = tmp_path / "out"
    try:
        code = main(["--repo", str(repo.path), "--pr-json", str(_pr_json(tmp_path, repo, [1])), "--out", str(out)])
    finally:
        listener.close()
    assert code == 0
    runs = json.loads((out / "results.jsonl").read_text())["runs"]
    assert [(run["base"], run["head"]) for run in runs] == [("failed", "failed"), ("passed", "passed")]


def test_cli_fails_closed_when_isolation_cannot_start(red_green_repo: FixtureRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty_bin = tmp_path / "bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    out = tmp_path / "out"
    argv = ["--repo", str(red_green_repo.path), "--pr-json", str(_pr_json(tmp_path, red_green_repo, [1])),
            "--out", str(out), "--python", sys.executable]
    assert main(argv) == 2
    assert not (out / "results.jsonl").exists()


def test_cli_resolves_a_relative_python_path(red_green_repo: FixtureRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "py").symlink_to(sys.executable)
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out"
    argv = ["--repo", str(red_green_repo.path), "--pr-json", str(_pr_json(tmp_path, red_green_repo, [1])),
            "--out", str(out), "--python", "./py", "--allow-network"]
    assert main(argv) == 0
    assert json.loads((out / "results.jsonl").read_text())["verdict"] == "proven"


def test_cli_survives_a_torn_results_line_and_skips_duplicate_prs(red_green_repo: FixtureRepo, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "results.jsonl").write_text('{"number": 1, "title": "fix: a\n\n')
    argv = ["--repo", str(red_green_repo.path), "--pr-json", str(_pr_json(tmp_path, red_green_repo, [1, 1])),
            "--out", str(out), "--allow-network"]
    assert main(argv) == 0
    lines = (out / "results.jsonl").read_text().splitlines()
    assert [json.loads(line)["number"] for line in lines] == [1]
