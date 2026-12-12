from __future__ import annotations

import re

from testfirst_gate.config import GateError

DECLARATION_KEY = "Test-First-Selector"
_DECLARATION = re.compile(rf"^\s*{DECLARATION_KEY}:[ \t]*(?P<value>.*?)\s*$")


def extract_selector(body: str | None) -> str | None:
    """Return the one selector declared in a PR body, or None when there is none.

    The key is case-sensitive and must start its line. One pair of surrounding
    backticks is removed so Markdown code formatting works. The value is not
    validated here; the runner validates it.
    """
    values = [
        match.group("value")
        for line in (body or "").splitlines()
        if (match := _DECLARATION.match(line))
    ]
    if not values:
        return None
    if len(values) > 1:
        raise GateError(
            f"the PR body declares {len(values)} {DECLARATION_KEY} lines; declare exactly one"
        )
    value = values[0]
    if len(value) >= 2 and value.startswith("`") and value.endswith("`"):
        value = value[1:-1].strip()
    if not value:
        raise GateError(f"the {DECLARATION_KEY} line is empty")
    return value
