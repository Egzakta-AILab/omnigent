"""Only structured, allowlisted facts cross the report publication boundary."""

import pytest

from omnigent.studio.reviews.github_report import (
    advisory_body,
    sign_report_request,
    verify_report_request,
)
from omnigent.studio.reviews.report import (
    ReviewerRunReport,
    ReviewFinding,
    ReviewReport,
    ReviewSynthesis,
    ReviewTriage,
    consolidate_reports,
)

_APPROVE = ReviewTriage(
    verdict="bot_may_approve", reason="private reviewer approval reason", question=None
)
_VETO = ReviewTriage(
    verdict="human_review_required", reason="private reviewer veto", question="private question"
)


@pytest.mark.parametrize(
    ("reviewer_triage", "synthesis_triage", "unsupported", "may_approve"),
    [
        (_APPROVE, None, False, True),
        (_APPROVE, _APPROVE, False, True),
        (_APPROVE, _VETO, False, False),
        (_VETO, _APPROVE, False, False),
        (None, _APPROVE, False, False),
        (_APPROVE, _APPROVE, True, False),
    ],
)
def test_public_report_uses_explicit_verdicts_and_checked_evidence(
    reviewer_triage: ReviewTriage | None,
    synthesis_triage: ReviewTriage | None,
    unsupported: bool,
    may_approve: bool,
) -> None:
    finding = ReviewFinding(
        title="private title",
        detail="private pasted conversation",
        severity="low",
        path="private-path.py",
        side="head",
        line=17,
    )
    report = consolidate_reports(
        [
            ReviewerRunReport(
                review_id="private-review-id",
                report=ReviewReport(
                    state="ready",
                    summary="private Linear title and notes",
                    findings=[finding],
                    unverified_findings=[finding] if unsupported else [],
                    citation_validation="checked",
                    triage=reviewer_triage,
                ),
            )
        ]
    )
    if synthesis_triage:
        report = report.model_copy(
            update={
                "synthesis": ReviewSynthesis(
                    state="ready", summary="private synthesis", triage=synthesis_triage
                )
            }
        )
    body = advisory_body(report)
    assert "private" not in body.lower()
    assert "Low 1" in body
    assert ("Bot may approve" in body) is may_approve
    assert ("Human review required" in body) is not may_approve


def test_report_authorization_binds_body_run_and_current_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = bytes.fromhex("ab" * 32)
    run_id = "a" * 32
    payload = b'{"github_report_repository_id":1}'
    timestamp = 1234567
    monkeypatch.setattr("omnigent.studio.reviews.github_report.time.time", lambda: timestamp)
    token = sign_report_request(secret, run_id, payload)
    assert verify_report_request(secret, run_id, bytearray(payload), token)
    assert not verify_report_request(secret, "b" * 32, bytearray(payload), token)
    assert not verify_report_request(secret, run_id, bytearray(payload + b" "), token)
    assert not verify_report_request(b"x" * 32, run_id, bytearray(payload), token)
    timestamp += 301
    assert not verify_report_request(secret, run_id, bytearray(payload), token)
