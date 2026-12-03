"""Project private Studio review evidence onto a GitHub-safe advisory report."""

from __future__ import annotations

import hmac
import os
import re
import time
from collections import Counter
from typing import Literal

from pydantic import Field, model_validator

from omnigent.studio.reviews.models import FrozenModel
from omnigent.studio.reviews.report import ConsolidatedReviewReport

REPORT_AUTH_HEADER = "X-Studio-Report-Authorization"
REPORT_SECRET_ENV = "OMNIGENT_STUDIO_REPORT_RECEIVER_SECRET"
_REPORT_REPOSITORIES_ENV = "OMNIGENT_STUDIO_REPORT_REPOSITORY_IDS"
_AUTH_MAX_AGE_SECONDS = 300
_AUTH_MAX_CLOCK_SKEW_SECONDS = 30
_RUN_ID = re.compile(r"[a-f0-9]{32}")


def report_receiver_secret() -> bytes | None:
    value = os.environ.get(REPORT_SECRET_ENV, "")
    if not re.fullmatch(r"[0-9A-Fa-f]{64}", value):
        return None
    return bytes.fromhex(value)


def report_repository_allowed(repository_id: int) -> bool:
    configured = os.environ.get(_REPORT_REPOSITORIES_ENV, "")
    repositories = [item.strip() for item in configured.split(",")]
    if not all(re.fullmatch(r"[1-9][0-9]{0,18}", item) for item in repositories):
        return False
    return str(repository_id) in repositories


def _signed_report_digest(
    secret: bytes, run_id: str, payload: bytes | bytearray, timestamp: int
) -> str:
    intent = f"v1\n{timestamp}\nPOST /v1/studio/review-runs/{run_id}/github-report\n"
    signature = hmac.new(secret, intent.encode("ascii"), "sha256")
    signature.update(payload)
    return signature.hexdigest()


def sign_report_request(secret: bytes, run_id: str, payload: bytes) -> str:
    if len(secret) != 32 or not _RUN_ID.fullmatch(run_id):
        raise ValueError("GitHub report authorization requires a key and canonical run ID")
    timestamp = int(time.time())
    return f"v1={timestamp}.{_signed_report_digest(secret, run_id, payload, timestamp)}"


def verify_report_request(
    secret: bytes, run_id: str, payload: bytearray, authorization: str
) -> bool:
    match = re.fullmatch(r"v1=([0-9]{1,12})\.([a-f0-9]{64})", authorization)
    if len(secret) != 32 or not _RUN_ID.fullmatch(run_id) or match is None:
        return False
    timestamp = int(match[1])
    age = int(time.time()) - timestamp
    return -_AUTH_MAX_CLOCK_SKEW_SECONDS <= age <= _AUTH_MAX_AGE_SECONDS and hmac.compare_digest(
        match[2], _signed_report_digest(secret, run_id, payload, timestamp)
    )


class GitHubReviewReportResult(FrozenModel):
    state: Literal["waiting", "incomplete", "published"]
    comment_id: int | None = Field(default=None, strict=True, gt=0)
    url: str | None = None

    @model_validator(mode="after")
    def validate_receipt(self) -> GitHubReviewReportResult:
        published = self.state == "published"
        if published != (self.comment_id is not None) or published != (self.url is not None):
            raise ValueError("Publication requires a GitHub comment receipt")
        return self


def advisory_body(report: ConsolidatedReviewReport) -> str:
    """Render fixed language and counts only. No agent- or user-authored text."""
    members = [entry.report for entry in report.reviewers]
    synthesis = report.synthesis
    unverified = sum(len(member.unverified_findings) for member in members)
    incomplete = (
        not members
        or unverified > 0
        or any(
            member.state != "ready"
            or member.citation_validation != "checked"
            or member.triage is None
            for member in members
        )
        or (
            synthesis is not None
            and (
                synthesis.state != "ready"
                or synthesis.triage is None
                or bool(synthesis.conflicts)
                or synthesis.follow_up is not None
            )
        )
    )
    vetoed = any(
        member.triage is not None and member.triage.verdict == "human_review_required"
        for member in members
    ) or (
        synthesis is not None
        and synthesis.triage is not None
        and synthesis.triage.verdict == "human_review_required"
    )
    if incomplete:
        reason = "Some citations or verdicts need further review in Studio."
    elif vetoed:
        reason = "A reviewer or the Orchestrator called for human judgment."
    else:
        reason = "The available verdicts support bot approval."
    recommendation = "Human review required" if incomplete or vetoed else "Bot may approve"
    evidence = (
        "Incomplete evidence."
        if incomplete
        else "Selected reviewer reports and captured diff citations checked."
    )
    locations = {
        (entry.finding.severity, entry.finding.path, entry.finding.side, entry.finding.line)
        for entry in report.findings
    }
    counts = Counter(severity for severity, _, _, _ in locations)
    groups = " · ".join(
        f"{severity.title()} {counts[severity]}"
        for severity in ("critical", "high", "medium", "low")
    )
    return (
        f"**Recommendation: {recommendation}.** {reason}\n\n"
        f"**Evidence:** {evidence} Reviewer reports: {len(members)}. "
        f"Unsupported citations: {unverified}.\n\n"
        f"**Finding locations by severity:** {groups}\n\n"
        "Advisory only."
    )
