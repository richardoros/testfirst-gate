"""Test-First gate: prove a fix PR's named test is red on base and green on head."""
from testfirst_gate.config import GateConfig
from testfirst_gate.gate import Actor, GateResult, PullRequest, Status, evaluate

__all__ = ["Actor", "GateConfig", "GateResult", "PullRequest", "Status", "evaluate"]
