import pytest

from testfirst_gate.config import GateError
from testfirst_gate.runners.pytest_runner import PytestRunner
from testfirst_gate.selector import extract_selector


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("Fixes the sum.\n\nTest-First-Selector: tests/test_calc.py::test_add\n", "tests/test_calc.py::test_add"),
        ("Test-First-Selector: `tests/test_calc.py::test_add`", "tests/test_calc.py::test_add"),
        ("  Test-First-Selector:   tests/test_calc.py::test_add   ", "tests/test_calc.py::test_add"),
        ("Test-First-Selector: tests/a/test_b.py::TestC::test_d\r\nmore", "tests/a/test_b.py::TestC::test_d"),
    ],
)
def test_extract_selector_finds_one(body, expected):
    assert extract_selector(body) == expected


@pytest.mark.parametrize(
    "body",
    [
        None,
        "",
        "No selector here",
        "See Test-First-Selector: tests/x.py::t",
        "test-first-selector: tests/x.py::t",
    ],
)
def test_extract_selector_returns_none_without_declaration(body):
    assert extract_selector(body) is None


def test_extract_selector_rejects_two_declarations():
    body = "Test-First-Selector: tests/a.py::t\nTest-First-Selector: tests/b.py::t"
    with pytest.raises(GateError, match="exactly one"):
        extract_selector(body)


@pytest.mark.parametrize(
    "body",
    [
        "Test-First-Selector:",
        "Test-First-Selector:   ",
        "Test-First-Selector: ``",
    ],
)
def test_extract_selector_rejects_empty_value(body):
    with pytest.raises(GateError, match="empty"):
        extract_selector(body)


@pytest.mark.parametrize(
    "selector",
    [
        "tests/test_calc.py::test_add",
        "tests/a/test_b.py::TestC::test_d",
        "test_top.py::test_x",
        "tests/test-dash.py::test_x",
        "tests/test_calc.py::test_add[1]",
        "tests/test_calc.py::TestA::test_b[case-1.5_x]",
    ],
)
def test_pytest_selector_accepts(selector):
    assert PytestRunner().validate_selector(selector) == selector
    assert PytestRunner().test_file(selector) == selector.split("::")[0]


@pytest.mark.parametrize(
    "selector",
    [
        "tests/test_calc.py",
        "../tests/test_calc.py::test_add",
        "tests/../test_calc.py::test_add",
        "/abs/test_calc.py::test_add",
        "-p tests/test_calc.py::test_add",
        "tests/test_calc.py::test_add; rm -rf /",
        "tests/test_calc.py::test_add[]",
        "tests/test_calc.py::test_add[a b]",
        "tests/test_calc.py::test_add[$(id)]",
        "tests/test_calc.py::test_add[1]::extra",
        "tests/test_calc.py::test_add[1][2]",
        "tests/test_calc.py::",
        "tests/test_calc.txt::test_add",
        "./tests/test_calc.py::test_add",
        "tests//test_calc.py::test_add",
        "",
    ],
)
def test_pytest_selector_rejects(selector):
    with pytest.raises(GateError, match="not a pytest node id"):
        PytestRunner().validate_selector(selector)
