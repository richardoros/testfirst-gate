"""Hermetic git fixture repos for the gate's own tests.

Every fixture builds a throwaway repo under tmp_path with a base commit on
``main`` and a head commit on ``fix``. Git ignores global/system config so a
developer's hooks or signing settings cannot change the result.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pytest

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Fixture Author",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture Author",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+00:00",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+00:00",
}

BUGGY_CALC = "def add(a, b):\n    return a - b\n"
FIXED_CALC = "def add(a, b):\n    return a + b\n"
TEST_CALC = (
    "from calc import add\n"
    "\n"
    "\n"
    "def test_add():\n"
    "    assert add(2, 3) == 5\n"
)
SELECTOR = "tests/test_calc.py::test_add"


@dataclass(frozen=True)
class FixtureRepo:
    path: Path
    base: str
    head: str


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, **GIT_ENV}
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _write(repo: Path, files: dict[str, str | None]) -> None:
    for relative, content in files.items():
        path = repo / relative
        if content is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


def build_repo(
    root: Path,
    base_files: dict[str, str],
    head_files: dict[str, str | None],
) -> FixtureRepo:
    repo = Path(tempfile.mkdtemp(prefix="repo-", dir=root))
    git(repo, "init", "-q", "-b", "main")
    _write(repo, dict(base_files))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "fix")
    _write(repo, head_files)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fix: head")
    head = git(repo, "rev-parse", "HEAD")
    return FixtureRepo(path=repo, base=base, head=head)


MakeRepo = Callable[[dict[str, str], dict[str, str | None]], FixtureRepo]


@pytest.fixture
def make_repo(tmp_path: Path) -> MakeRepo:
    def _make(
        base_files: dict[str, str], head_files: dict[str, str | None]
    ) -> FixtureRepo:
        return build_repo(tmp_path, base_files, head_files)

    return _make


@pytest.fixture
def red_green_repo(make_repo: MakeRepo) -> FixtureRepo:
    """The test fails on base (bug) and passes on head (fix)."""
    return make_repo(
        {"calc.py": BUGGY_CALC},
        {"calc.py": FIXED_CALC, "tests/test_calc.py": TEST_CALC},
    )


@pytest.fixture
def red_red_repo(make_repo: MakeRepo) -> FixtureRepo:
    """The head adds the test but does not fix the bug."""
    return make_repo(
        {"calc.py": BUGGY_CALC},
        {"calc.py": BUGGY_CALC + "# touched\n", "tests/test_calc.py": TEST_CALC},
    )


@pytest.fixture
def green_green_repo(make_repo: MakeRepo) -> FixtureRepo:
    """The code was already correct on base, so the test proves nothing."""
    return make_repo(
        {"calc.py": FIXED_CALC},
        {"calc.py": FIXED_CALC + "# touched\n", "tests/test_calc.py": TEST_CALC},
    )
