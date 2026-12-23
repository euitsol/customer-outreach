"""Website checkers. Pure functions of a URL: they fetch, measure and report findings; no database.

A checker returns a `Result`. "Couldn't tell" is never reported as a problem: a blocked, timed-out or
bot-challenged site raises `Unknown`.
"""
from dataclasses import dataclass, field


class Unknown(Exception):
    """The site could not be checked (blocked, unreachable, challenge page). Not a finding."""


class NotConfigured(Exception):
    """This checker needs something that is missing (API key, browser)."""


@dataclass
class Result:
    score: int | None = None
    final_url: str | None = None
    metrics: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)          # [{"code", "evidence"}]
    screenshots: dict = field(default_factory=dict)       # screen -> (content_type, bytes)

    def add(self, code, evidence=""):
        self.findings.append({"code": code, "evidence": str(evidence)[:600]})
