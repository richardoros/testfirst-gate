# testfirst-gate

A GitHub Action that checks an AI agent's fix PR for proof that it fixes something. The PR names one test.
The gate runs that test twice in clean exports of the repository:

1. On the **base** commit, with the head's copy of the test file. The test must fail there.
2. On the **head** commit. The test must pass there.

Make the gate a required check. GitHub auto-merge then merges a fix PR only after the proof passes.

[![CI](https://github.com/richardoros/testfirst-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/richardoros/testfirst-gate/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Runner: pytest](https://img.shields.io/badge/runner-pytest-0a9edc)
![Network: none in tests](https://img.shields.io/badge/tests-hermetic-brightgreen)

```mermaid
flowchart LR
    subgraph BASE["Base commit: bug present"]
        B1["base tree + head's test file"] --> B2["run the named test"] --> B3["must FAIL 🔴"]
    end
    subgraph HEAD["Head commit: fix applied"]
        H1["head tree"] --> H2["run the named test"] --> H3["must PASS 🟢"]
    end
    B3 --> V{"both true?"}
    H3 --> V
    V -- yes --> OK["check green ✅<br/>auto-merge may proceed"]
    V -- no --> NO["check red ❌<br/>names the half that failed"]
```

> License: MIT (see `LICENSE`).

## Declaring the test

Put exactly one line in the PR body:

```
Test-First-Selector: tests/test_calc.py::test_add
```

- The key is case-sensitive and must start its line. One pair of backticks around the value is allowed.
- The pytest runner accepts a relative `path.py::name` (or `path.py::Class::name`), optionally ending in one
  parametrized id such as `[2-3-5]` (letters, digits, `_`, `.`, `-`). It rejects `..`, absolute paths, options
  and shell syntax.
- Two declarations, an empty value or a malformed selector fail the check.

## What the gate decides

```mermaid
flowchart TD
    A["PR event: opened, edited, synchronize, labeled, ..."] --> B{"Fix PR?<br/>title, label or changed path"}
    B -- no --> NA["not applicable · exit 0"]
    B -- yes --> C{"Skip label present?"}
    C -- "applied by a verified human" --> SK["skipped · logs who applied it · exit 0"]
    C -- "bot, agent or unknown actor" --> F1["failed · exit 1"]
    C -- no --> D{"Exactly one<br/>Test-First-Selector line?"}
    D -- no --> F2["failed with instructions · exit 1"]
    D -- yes --> E["run the test on base<br/>then on head"]
    E --> H{"red on base<br/>and green on head?"}
    H -- yes --> P["passed · exit 0"]
    H -- no --> F3["failed · names the base, head or both halves · exit 1"]
```

| Situation | Result | Exit |
|---|---|---|
| No fix trigger matches (title, labels, paths) | not applicable | 0 |
| Fix PR, skip label applied by a verified human | **skipped**; the log names the label and who applied it | 0 |
| Fix PR, skip label applied by a bot, an agent account, an unlisted user, or an unknown actor | failed | 1 |
| Fix PR without a `Test-First-Selector` line | failed, with instructions | 1 |
| Red on base, green on head | **passed** | 0 |
| Green on base | failed: "the base half failed" (the test does not reproduce the bug) | 1 |
| Red on head | failed: "the head half failed" (the fix does not work) | 1 |
| Both wrong | failed: "both halves failed" | 1 |

On base, "red" means an assertion failure, or an import, collection or fixture error. An error counts because a
test of a new function cannot import it on base. The log marks this case: check that the error is the bug and not a
missing helper. Skipped tests, xfailed tests, a selector that matches nothing and timeouts never count as red
on base or as green on head.

Set `strict-base: true` to require an assertion failure on base. Import, collection and fixture errors then fail the base half.

## Fix triggers

A PR is a fix PR when **any** configured trigger matches:

- `fix-title-regex` (default `(?i)^fix(\([^)]*\))?!?:\s`, which matches `fix: …`, `fix(api): …` and `Fix!: …`)
- `fix-labels`, for example `bug`
- `fix-paths`: fnmatch globs on changed files, where `*` also matches `/`, for example `src/*.py`

Set any input to an empty string to turn that trigger off.

## The skip label

Some fixes cannot be expressed as a test. For those, a human adds the skip label (default `test-first-skip`). The
gate then reports **skipped**, and the check output and an Actions notice name who applied the label. The gate
checks who applied it:

- On a `labeled` event, it reads the event sender.
- On other events, it asks the issue-events API, with the job token and `issues: read`, for the last
  `labeled` event of that label.
- It refuses bots (`type: Bot` or a `[bot]` login), logins in `agent-actors`, and logins outside
  `skip-label-allowed-actors` when that list is set. It also refuses when it cannot find out who applied the label.

If an agent runs under a normal user account, list that account in `agent-actors`.

## Re-runs and the PR body

The workflow listens to `edited`, so changing the PR body (and its selector) starts a fresh run.
**Re-running an old workflow run replays that run's stored event, with the PR body as it was then.** GitHub's
re-run docs state that a re-run keeps the original event's `GITHUB_SHA` and `GITHUB_REF`. After you
edit the body, use the new run that the `edited` event started. Do not re-run the old one.

## Worked example

`calc.py` on `main` (base) has a bug:

```python
def add(a, b):
    return a - b
```

The agent's PR, titled `fix: add returns the sum`, changes it to `return a + b` and adds
`tests/test_calc.py`:

```python
from calc import add


def test_add():
    assert add(2, 3) == 5
```

The PR body says `Test-First-Selector: tests/test_calc.py::test_add`. The gate prints (real output, shortened):

```
Test-First proof passed: tests/test_calc.py::test_add is red on base and green on head.
  Applies because: title matches the fix title regex.
  base half ok: red on base d5221b8eb26b (failed; exit 1, 1 failed).
  head half ok: green on head 12db35d6961d (exit 0, 1 passed).
```

Suppose the agent adds the test but leaves the bug in place. The check then fails:

```
Test-First proof failed: the head half failed for tests/test_calc.py::test_add.
  base half ok: red on base d5221b8eb26b (failed; exit 1, 1 failed).
  head half FAILED: the test fails on head, so the fix does not work (exit 1, 1 failed).
```

Locally, the same proof runs without GitHub:

```
PYTHONPATH=src python -m testfirst_gate --repo /path/to/repo --base <base-sha> --head <head-sha> \
  --title "fix: add returns the sum" --body-file pr-body.md
```

## Backtest your merged fix PRs

The backtest shows how many past fix PRs would have passed the gate. It replays each one on its merge commit:
base is the first parent, head is the merge commit. A past PR has no selector line, so the backtest tries the
test functions that the PR added or changed, new ones first. It stops at the first test that proves the fix.

```
PYTHONPATH=src python -m testfirst_gate.backtest --repo /path/to/clone --gh-repo owner/name --limit 30 \
  --python /path/to/venv/bin/python --out backtest-out
```

- `--python` names an interpreter that has the repository's test dependencies.
- The tests run in an empty network namespace (`unshare -rn`), so old code cannot reach services on the host.
  `--allow-network` turns this off.
- `results.jsonl` gets one line per PR. A second run skips the PRs that are already in it.
- `summary.md` holds the count per verdict, without PR titles or test names.

| Verdict | Meaning |
|---|---|
| `proven` | a changed test fails on base with an assertion and passes on head |
| `proven_by_error` | the same, but the test errored on base (import or collection); `strict-base` refuses this |
| `vacuous` | every test tried also passes on base, so none of them proves the fix |
| `not_green_on_head` | the test failed or errored on head in this environment |
| `inconclusive` | the test was skipped, not found, timed out or blocked |
| `no_candidate` | Python test files changed, but no test function was added or changed |
| `other_tests_only` | only test files of other languages changed |
| `no_test_change` | the PR changed no test file |
| `missing_commit` | the merge commit is not in the clone |

Known limits:

- Old commits run with today's dependencies, so dependency drift shows up as `not_green_on_head`. So do tests
  that need a service such as Redis, because the network namespace has no listeners.
- base is the merge commit's first parent. That is right for squash and merge commits. For a rebase-merged PR
  with several commits, only its last commit is judged.
- Inside the namespace the tests run as uid 0. A test that behaves differently under root can change its verdict.
- Tests defined under module-level `if` or `try` blocks, and test methods inherited by a new class, are not tried.

## Sample workflow

The full file is in [`examples/test-first.yml`](examples/test-first.yml):

```yaml
name: test-first
on:
  pull_request:
    types: [opened, edited, synchronize, reopened, ready_for_review, labeled, unlabeled]
permissions:
  contents: read
  issues: read
concurrency:
  group: test-first-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  test-first:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0, persist-credentials: false }
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: python -m pip install -r requirements-dev.txt   # dependencies only, not the project
      - uses: richardoros/testfirst-gate@v0.1.0              # or pin the full commit SHA
        with:
          fix-labels: bug
          agent-actors: my-agent-machine-user
```

Then make the `test-first` check required in branch protection or a ruleset, and turn on auto-merge.

## Pitfalls

- **Never use `pull_request_target`.** The gate runs PR code, and that trigger runs it with secrets.
- **No job-level `if:`.** A skipped job counts as success for a required check. The gate reports
  "not applicable" itself.
- **Install dependencies, not the project.** Each test run gets its exported tree (and `tree/src`) first on
  `PYTHONPATH`. An installed copy of the project in a layout other than flat or `src/` could leak head code into
  the base run. That fails closed ("the base half failed"), but it blocks a valid fix.
- **Merge queues:** on `merge_group` events the gate reports not applicable. The proof already ran on the PR.
- **Agent PRs and Actions approval:** some agents' PRs need a human to approve workflow runs. Until then, the
  required check stays pending.

## Isolation and its limits

- Each commit is written out with a private git index (`read-tree` plus `checkout-index`). The caller's checkout,
  index and worktree list stay untouched, and `export-ignore` attributes cannot hide tests.
- The head test file is copied onto base only as a regular file, never through a symlink.
- The test process gets an allowlisted environment, with no `GITHUB_TOKEN` and no caller `PYTHONPATH`. It also
  gets a scratch `HOME` and `TMPDIR`, and a timeout that kills its whole process group.
- This is not a sandbox. PR code runs with the runner's user rights, as it would in any CI job. An opt-in bubblewrap
  runner is planned; the default stays unsandboxed.

## Other languages

A runner implements `validate_selector`, `test_file` and `run` (see `src/testfirst_gate/runners/base.py`). It is
registered in `RUNNERS` and chosen with the `runner` input. Only `pytest` exists today.

## Development

```
pytest -q
```

The suite builds throwaway git repos under `tmp_path` and runs real pytest subprocesses. It needs no network.
The fixture repos are built with git global and system config ignored, so local hooks and signing settings cannot
change them.
