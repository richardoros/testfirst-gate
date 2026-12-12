from __future__ import annotations

from dataclasses import dataclass

DEFAULT_FIX_TITLE_REGEX = r"(?i)^fix(\([^)]*\))?!?:\s"
DEFAULT_SKIP_LABEL = "test-first-skip"


class GateError(Exception):
    """A malformed declaration or configuration. The gate reports it and fails."""


@dataclass(frozen=True)
class GateConfig:
    """When the gate applies, who may skip it, and how it runs the test.

    A PR is a fix PR when any configured trigger matches: the title regex, one
    of the labels, or one changed file matching one of the globs. An empty
    trigger is off.
    """

    fix_title_regex: str = DEFAULT_FIX_TITLE_REGEX
    fix_labels: tuple[str, ...] = ()
    fix_paths: tuple[str, ...] = ()
    skip_label: str = DEFAULT_SKIP_LABEL
    skip_label_allowed_actors: tuple[str, ...] = ()
    agent_actors: tuple[str, ...] = ()
    runner: str = "pytest"
    timeout_seconds: float = 300.0
    strict_base: bool = False

    def __post_init__(self) -> None:
        if not self.timeout_seconds > 0:
            raise GateError(f"timeout must be a positive number of seconds, got {self.timeout_seconds!r}")
        if self.timeout_seconds > 3600:
            raise GateError(f"timeout must be at most 3600 seconds, got {self.timeout_seconds!r}")
