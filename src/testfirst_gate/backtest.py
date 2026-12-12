"""Replay a repository's merged fix PRs through the gate.

Each merged fix PR is judged on its merge commit: base is the commit's first
parent and head is the commit itself. The PR carries no ``Test-First-Selector``
line, so the backtest tries the test functions the PR added or changed, new
ones first, and stops at the first one that proves the fix. A PR gets one
verdict; ``summarize`` turns the verdicts into counts without titles.

    python -m testfirst_gate.backtest --repo <clone> --gh-repo owner/name --limit 30 --out <dir>
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path, PurePosixPath

from testfirst_gate import gitops
from testfirst_gate.config import DEFAULT_FIX_TITLE_REGEX, GateConfig, GateError
from testfirst_gate.gate import PullRequest, evaluate
from testfirst_gate.runners.base import Outcome, Runner
from testfirst_gate.runners.pytest_runner import PytestRunner

DEFAULT_TEST_GLOBS = ("test_*.py", "*_test.py")
# Test files of other languages: counted, never run.
_OTHER_TESTS = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)__tests__/")
_PYTHON_TEST_DIRS = {"tests", "test"}
TAIL_CHARS = 2000
# The isolated interpreter must still reach its own loopback listeners.
_LOOPBACK_PROBE = (
    "import socket; s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); "
    "socket.create_connection(s.getsockname(), timeout=2).close()"
)


class Verdict(str, Enum):
    PROVEN = "proven"  # a changed test fails on base (assertion) and passes on head
    PROVEN_BY_ERROR = "proven_by_error"  # same, but base errored (import/collection); strict-base would refuse
    VACUOUS = "vacuous"  # every proving attempt ran green on base too
    NOT_GREEN_ON_HEAD = "not_green_on_head"  # the test failed or errored on head in this environment
    INCONCLUSIVE = "inconclusive"  # skipped, not found, timed out or blocked
    NO_CANDIDATE = "no_candidate"  # Python test files changed, but no test function was added or changed
    OTHER_TESTS_ONLY = "other_tests_only"  # only non-Python test files changed
    NO_TEST_CHANGE = "no_test_change"
    MISSING_COMMIT = "missing_commit"  # the merge commit is not in the local clone


@dataclass(frozen=True)
class FixPR:
    number: int
    title: str
    merged_at: str
    merge_commit: str


@dataclass(frozen=True)
class CandidateRun:
    selector: str
    status: str
    base: str | None
    head: str | None
    base_summary: str
    head_summary: str
    detail: str
    base_tail: str
    head_tail: str


@dataclass
class PRResult:
    number: int
    title: str
    merged_at: str
    base: str
    head: str
    verdict: Verdict
    candidates_total: int = 0
    runs: list[CandidateRun] = field(default_factory=list)


def parse_pr_list(text: str, fix_title_regex: str) -> list[FixPR]:
    """Turn ``gh pr list --json number,title,mergedAt,mergeCommit`` into fix PRs, newest first."""
    pattern = re.compile(fix_title_regex)
    prs = [
        FixPR(
            number=int(item["number"]),
            title=str(item.get("title") or ""),
            merged_at=str(item.get("mergedAt") or ""),
            merge_commit=str((item.get("mergeCommit") or {}).get("oid") or ""),
        )
        for item in json.loads(text)
    ]
    fixes = [pr for pr in prs if pattern.search(pr.title)]
    return sorted(fixes, key=lambda pr: pr.merged_at, reverse=True)


def _show(repo: Path, revision: str, path: str) -> str | None:
    result = gitops.git(repo, "show", f"{revision}:{path}")
    return result.stdout.decode(errors="replace") if result.returncode == 0 else None


def _name(node: ast.expr) -> str:
    """The last name in ``x``, ``a.x`` or ``a.x(...)``."""
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _test_nodes(source: str, path: str) -> dict[str, str]:
    """Map each pytest node id in source to a dump of its definition.

    Follows pytest's default collection: ``test*`` functions that are not fixtures,
    inside the module or inside ``Test*`` classes and ``unittest.TestCase`` subclasses.
    Tests under module-level ``if``/``try`` blocks and inherited methods are not seen.
    """
    nodes: dict[str, str] = {}

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                if not any(_name(decorator) == "fixture" for decorator in node.decorator_list):
                    nodes[f"{prefix}::{node.name}"] = ast.dump(node)
            elif isinstance(node, ast.ClassDef) and (
                node.name.startswith("Test") or any(_name(base).endswith("TestCase") for base in node.bases)
            ):
                visit(node.body, f"{prefix}::{node.name}")

    visit(ast.parse(source).body, path)
    return nodes


def _is_python_test(path: str, globs: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(PurePosixPath(path).name, glob) for glob in globs)


def _changed_with_origin(repo: Path, base: str, head: str) -> list[tuple[str, str]]:
    """(head path, base path) for each file that head adds, changes, renames or copies."""
    result = gitops.git(repo, "diff", "-M", "--name-status", "-z", base, head)
    if result.returncode:
        raise GateError(f"git diff failed: {result.stderr.decode(errors='replace').strip()}")
    fields = result.stdout.decode(errors="replace").split("\0")
    pairs: list[tuple[str, str]] = []
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index]
        if status[0] in "RC":
            pairs.append((fields[index + 2], fields[index + 1]))
            index += 3
            continue
        if status[0] != "D":
            pairs.append((fields[index + 1], fields[index + 1]))
        index += 2
    return pairs


def candidate_tests(repo: Path, base: str, head: str, globs: tuple[str, ...]) -> list[str]:
    """Node ids of test functions that head adds or changes: new ones first, then changed ones.

    A renamed or moved test file is compared with its old path, so its unchanged tests stay out.
    """
    new: list[str] = []
    changed: list[str] = []
    for path, base_path in _changed_with_origin(repo, base, head):
        if not _is_python_test(path, globs):
            continue
        head_source = _show(repo, head, path)
        if head_source is None:
            continue  # deleted on head
        try:
            head_nodes = _test_nodes(head_source, path)
        except (SyntaxError, ValueError):
            continue
        base_source = _show(repo, base, base_path)
        try:
            base_nodes = _test_nodes(base_source, path) if base_source is not None else {}
        except (SyntaxError, ValueError):
            base_nodes = {}
        for node_id, dump in head_nodes.items():
            if node_id not in base_nodes:
                new.append(node_id)
            elif base_nodes[node_id] != dump:
                changed.append(node_id)
    return new + changed


def _first_parent(repo: Path, commit: str) -> str | None:
    if not commit:
        return None
    result = gitops.git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^1^{{commit}}")
    return result.stdout.decode().strip() if result.returncode == 0 else None


def _classify(runs: list[CandidateRun]) -> Verdict:
    pairs = [(run.base, run.head) for run in runs]
    if ("failed", "passed") in pairs:
        return Verdict.PROVEN
    if ("error", "passed") in pairs:
        return Verdict.PROVEN_BY_ERROR
    if ("passed", "passed") in pairs:
        return Verdict.VACUOUS
    if any(head in (Outcome.FAILED.value, Outcome.ERROR.value) for _, head in pairs):
        return Verdict.NOT_GREEN_ON_HEAD
    return Verdict.INCONCLUSIVE


def _no_candidate_verdict(changed: list[str], globs: tuple[str, ...]) -> Verdict:
    for path in changed:
        parts = PurePosixPath(path).parts
        if path.endswith(".py") and (_is_python_test(path, globs) or _PYTHON_TEST_DIRS & set(parts[:-1])):
            return Verdict.NO_CANDIDATE
    if any(_OTHER_TESTS.search(path) for path in changed):
        return Verdict.OTHER_TESTS_ONLY
    return Verdict.NO_TEST_CHANGE


def backtest_pr(
    repo: Path | str,
    pr: FixPR,
    *,
    runner: Runner,
    globs: tuple[str, ...],
    max_candidates: int,
    timeout: float,
) -> PRResult:
    repo = Path(repo).resolve()
    base = _first_parent(repo, pr.merge_commit)
    if base is None:
        return PRResult(pr.number, pr.title, pr.merged_at, "", pr.merge_commit, Verdict.MISSING_COMMIT)
    head = gitops.resolve_commit(repo, pr.merge_commit, "head")
    result = PRResult(pr.number, pr.title, pr.merged_at, base, head, Verdict.INCONCLUSIVE)
    candidates = candidate_tests(repo, base, head, globs)
    result.candidates_total = len(candidates)
    if not candidates:
        result.verdict = _no_candidate_verdict(gitops.changed_files(repo, base, head), globs)
        return result
    # "^" matches every title: the backtest measures the proof, not the trigger.
    config = GateConfig(fix_title_regex="^", timeout_seconds=timeout)
    for selector in candidates[:max_candidates]:
        gate = evaluate(repo, PullRequest(pr.title, f"Test-First-Selector: {selector}", (), base, head), config, runner)
        base_run, head_run = gate.base_run, gate.head_run
        run = CandidateRun(
            selector=selector,
            status=gate.status.value,
            base=base_run.outcome.value if base_run else None,
            head=head_run.outcome.value if head_run else None,
            base_summary=base_run.summary if base_run else "",
            head_summary=head_run.summary if head_run else "",
            detail=gate.summary,
            base_tail=(base_run.output_tail if base_run else "")[-TAIL_CHARS:],
            head_tail=(head_run.output_tail if head_run else "")[-TAIL_CHARS:],
        )
        result.runs.append(run)
        if (run.base, run.head) == ("failed", "passed"):
            break
    result.verdict = _classify(result.runs)
    return result


def summarize(results: list[PRResult]) -> str:
    """Counts per verdict. PR titles and test names stay out, so the table can be shared."""
    total = len(results)
    dates = sorted(r.merged_at[:10] for r in results if r.merged_at)
    lines = [f"# Backtest: {total} merged fix PRs"]
    if dates:
        lines.append(f"\nMerged {dates[0]} to {dates[-1]}.")
    lines += ["", "| Verdict | PRs | Share |", "|---|---|---|"]
    for verdict in Verdict:
        count = sum(1 for r in results if r.verdict is verdict)
        share = f"{round(100 * count / total)}%" if total else "-"
        lines.append(f"| {verdict.value} | {count} | {share} |")
    ran = [r for r in results if r.runs]
    proven = sum(1 for r in ran if r.verdict in (Verdict.PROVEN, Verdict.PROVEN_BY_ERROR))
    lines.append(f"\nPRs with a changed test that ran: {len(ran)}. Proven among them: {proven}.")
    return "\n".join(lines) + "\n"


def netless_python(python: str, directory: Path) -> Path:
    """Write a wrapper that runs python in a fresh network namespace (loopback only, no listeners)."""
    wrapper = directory / "netless-python"
    inner = 'ip link set lo up && exec "$0" "$@"'
    wrapper.write_text(f"#!/bin/sh\nexec unshare -rn sh -c {shlex.quote(inner)} {shlex.quote(python)} \"$@\"\n")
    wrapper.chmod(0o755)
    return wrapper


def _load_done(results_file: Path) -> list[PRResult]:
    """Read finished PRs. A torn or blank line is dropped, so its PR runs again."""
    done: list[PRResult] = []
    if not results_file.exists():
        return done
    kept: list[str] = []
    lines = results_file.read_text().splitlines()
    for line in lines:
        try:
            data = json.loads(line)
            runs = [CandidateRun(**run) for run in data.pop("runs")]
            done.append(PRResult(**{**data, "verdict": Verdict(data["verdict"])}, runs=runs))
        except (ValueError, TypeError, KeyError):
            continue
        kept.append(line)
    if len(kept) != len(lines):
        print(f"dropped {len(lines) - len(kept)} unreadable line(s) from {results_file}", file=sys.stderr)
        results_file.write_text("".join(line + "\n" for line in kept))
    return done


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m testfirst_gate.backtest", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--repo", required=True, help="git clone that contains the merge commits")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--gh-repo", help="owner/name; lists merged PRs with the gh CLI")
    source.add_argument("--pr-json", help="file with gh pr list --json number,title,mergedAt,mergeCommit output")
    parser.add_argument("--scan", type=int, default=500, help="merged PRs to list from GitHub")
    parser.add_argument("--limit", type=int, default=30, help="newest fix PRs to backtest")
    parser.add_argument("--fix-title-regex", default=DEFAULT_FIX_TITLE_REGEX)
    parser.add_argument("--test-glob", action="append", help="test file name glob (repeat); default test_*.py, *_test.py")
    parser.add_argument("--python", default=sys.executable, help="interpreter with the repo's test dependencies")
    parser.add_argument("--max-candidates", type=int, default=3, help="tests tried per PR")
    parser.add_argument("--timeout", type=float, default=300.0, help="seconds per test run")
    parser.add_argument(
        "--allow-network",
        action="store_true",
        help="run tests with the host network; by default they run in an empty network namespace",
    )
    parser.add_argument("--out", required=True, help="directory for results.jsonl and summary.md")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.pr_json:
        text = Path(args.pr_json).read_text()
    else:
        text = subprocess.run(
            ["gh", "pr", "list", "-R", args.gh_repo, "--state", "merged", "--limit", str(args.scan),
             "--json", "number,title,mergedAt,mergeCommit"],
            check=True, capture_output=True, text=True,
        ).stdout
    prs = parse_pr_list(text, args.fix_title_regex)[: args.limit]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results_file = out / "results.jsonl"
    results = _load_done(results_file)
    done = {r.number for r in results}
    globs = tuple(args.test_glob or DEFAULT_TEST_GLOBS)
    found = shutil.which(args.python)
    if found is None:
        print(f"--python {args.python!r} is not an executable", file=sys.stderr)
        return 2
    interpreter = os.path.abspath(found)
    with tempfile.TemporaryDirectory(prefix="testfirst-backtest-") as temp:
        python = interpreter
        if not args.allow_network:
            python = str(netless_python(interpreter, Path(temp)))
            probe = subprocess.run([python, "-c", _LOOPBACK_PROBE], capture_output=True, text=True)
            if probe.returncode:
                print(f"network isolation failed ({probe.stderr.strip()}); pass --allow-network to run without it",
                      file=sys.stderr)
                return 2
        runner = PytestRunner(python=python)
        for pr in prs:
            if pr.number in done:
                continue
            try:
                result = backtest_pr(args.repo, pr, runner=runner, globs=globs,
                                     max_candidates=args.max_candidates, timeout=args.timeout)
            except GateError as exc:
                print(f"#{pr.number}: {exc}", file=sys.stderr)
                continue
            results.append(result)
            done.add(pr.number)
            with results_file.open("a") as handle:
                handle.write(json.dumps({**asdict(result), "verdict": result.verdict.value}) + "\n")
            print(f"#{pr.number} {result.verdict.value} ({len(result.runs)}/{result.candidates_total} tests run)",
                  flush=True)
    (out / "summary.md").write_text(summarize(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
