"""Exercise the trusted publisher against a mock GitHub REST API."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from filelock import FileLock, Timeout

from omnigent.server import github_review_report
from omnigent.workspace_fs import WorkspaceReaderError

_PR = "https://github.com/example/project/pull/42"
_REPO = "/repos/example/project"
_BASE = "a" * 40
_HEAD = "b" * 40


class _GitHub:
    def __init__(self, shared_data_dir: Path) -> None:
        self.shared_data_dir = shared_data_dir
        self.after_write: Callable[[str, int], None] = lambda method, comment_id: None
        self.comments: dict[int, dict[str, Any]] = {}
        self.writes: list[tuple[str, int]] = []
        self.next_id = 100
        self.head = _HEAD
        self.base = _BASE
        self.repo_id = 99
        self.lose_create_response = False
        self.lose_edit_response = False

    def comment(self, comment_id: int, body: str, *, bot: bool = True) -> dict[str, Any]:
        return {
            "id": comment_id,
            "body": body,
            "issue_url": f"https://api.github.com{_REPO}/issues/42",
            "user": {"id": 15 if bot else 16, "login": "reviewer[bot]", "type": "Bot"},
            "performed_via_github_app": {"id": 4},
        }

    def respond(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        auth = request.headers.get("Authorization")
        if path in {"/app", f"{_REPO}/installation", "/app/installations/66/access_tokens"}:
            assert auth == "Bearer app-jwt"
            if path == "/app":
                return httpx.Response(200, json={"id": 4, "slug": "reviewer"})
            if path.endswith("/installation"):
                return httpx.Response(200, json={"id": 66, "app_id": 4})
            assert json.loads(request.content) == {
                "repository_ids": [99],
                "permissions": {"pull_requests": "write"},
            }
            return httpx.Response(201, json={"token": "installation-credential"})

        assert request.url.host == "api.github.com"
        assert auth == "Bearer installation-credential"
        if path == "/users/reviewer[bot]":
            return httpx.Response(200, json={"id": 15, "login": "reviewer[bot]", "type": "Bot"})
        if path == f"{_REPO}/pulls/42":
            return httpx.Response(
                200,
                json={
                    "number": 42,
                    "state": "open",
                    "base": {
                        "sha": self.base,
                        "repo": {"id": self.repo_id, "full_name": "Example/Project"},
                    },
                    "head": {"sha": self.head},
                },
            )
        if path == f"{_REPO}/issues/42/comments":
            if method == "GET":
                return httpx.Response(200, json=list(self.comments.values()))
            assert method == "POST"
            comment_id = self.next_id
            self.next_id += 1
            self.writes.append((method, comment_id))
            new = self.comment(comment_id, json.loads(request.content)["body"])
            self.comments[comment_id] = new
            self.after_write(method, comment_id)
            if self.lose_create_response:
                raise httpx.ReadTimeout("lost response", request=request)
            return httpx.Response(201, json=new)

        assert path.startswith(f"{_REPO}/issues/comments/")
        comment_id = int(path.rsplit("/", 1)[1])
        comment = self.comments[comment_id]
        if method == "DELETE":
            self.writes.append((method, comment_id))
            del self.comments[comment_id]
            return httpx.Response(204)
        if method == "PATCH":
            self.writes.append((method, comment_id))
            comment["body"] = json.loads(request.content)["body"]
            self.after_write(method, comment_id)
            if self.lose_edit_response:
                self.lose_edit_response = False
                raise httpx.ReadTimeout("lost response", request=request)
        return httpx.Response(200, json=comment)


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _GitHub:
    github = _GitHub(tmp_path)
    client = httpx.Client
    transport = httpx.MockTransport(github.respond)
    monkeypatch.setattr(
        github_review_report.httpx, "Client", lambda **kw: client(transport=transport, **kw)
    )
    monkeypatch.setattr(github_review_report, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(github_review_report, "mint_github_app_jwt", lambda app, key: "app-jwt")
    key_path = tmp_path / "key"
    key_path.touch(mode=0o600)
    monkeypatch.setenv("OMNIGENT_STUDIO_REPORT_GITHUB_APP_ID", "4")
    monkeypatch.setenv("OMNIGENT_STUDIO_REPORT_GITHUB_APP_KEY_FILE", str(key_path))
    return github


def _publish(*, head: str = _HEAD) -> dict[str, object]:
    return github_review_report.publish_github_review_report(
        pr_url=_PR, github_repository_id=99, base_sha=_BASE, head_sha=head, body="Advisory report."
    )


def test_upserts_verified_comment_and_ignores_marker_from_other_bot(github: _GitHub) -> None:
    github.comments[90] = github.comment(90, f"{github_review_report._MARKER}\nFake", bot=False)
    receipt = {"url": f"{_PR}#issuecomment-100", "comment_id": 100}
    assert _publish() == receipt
    assert _publish() == receipt
    github.head = "c" * 40
    assert _publish(head=github.head) == receipt
    assert github.writes == [("POST", 100), ("PATCH", 100)]
    assert f"Base `{_BASE}` · Head `{github.head}`" in github.comments[100]["body"]
    assert github.comments[90]["body"].endswith("Fake")


def test_recovers_lost_create_and_reconciles_owned_duplicates(github: _GitHub) -> None:
    github.lose_create_response = True
    assert _publish()["comment_id"] == 100
    github.comments[101] = github.comment(101, github.comments[100]["body"])
    assert _publish()["comment_id"] == 100
    assert github.writes == [("POST", 100), ("DELETE", 101)]
    assert list(github.comments) == [100]


@pytest.mark.parametrize(
    ("field", "value"), [("base", "c" * 40), ("head", "c" * 40), ("repo_id", 98)]
)
def test_rejects_stale_or_substituted_target_before_writing(
    github: _GitHub, field: str, value: object
) -> None:
    setattr(github, field, value)
    with pytest.raises(WorkspaceReaderError, match="no longer matches") as error:
        _publish()
    assert error.value.status == 409
    assert github.writes == []


@pytest.mark.parametrize(
    ("existing", "lost_response"), [(False, False), (False, True), (True, False), (True, True)]
)
def test_replaces_stale_recommendation_after_revision_changes_during_write(
    github: _GitHub, existing: bool, lost_response: bool
) -> None:
    _next_head = "c" * 40
    if existing:
        _publish()
        github.head = _next_head

    def change_revision(method: str, comment_id: int) -> None:
        github.head = "d" * 40
        github.lose_create_response = method == "POST" and lost_response
        github.lose_edit_response = method == "PATCH" and lost_response
        github.after_write = lambda method, comment_id: None
        # A separate publisher using the shared data directory cannot enter recovery.
        lock = github.shared_data_dir / "github" / "studio-report-locks" / "99-42.lock"
        with pytest.raises(Timeout), FileLock(lock, timeout=0):
            pytest.fail("The PR lock was released before reconciliation")

    github.after_write = change_revision
    reviewed_head = _next_head if existing else _HEAD
    with pytest.raises(WorkspaceReaderError, match="no longer matches") as error:
        _publish(head=reviewed_head)
    assert error.value.status == 409
    assert github.writes[-2:] == [("PATCH" if existing else "POST", 100), ("PATCH", 100)]
    body = github.comments[100]["body"]
    assert "Studio review superseded" in body
    assert "Advisory report" not in body
    assert reviewed_head in body

    assert _publish(head=github.head)["comment_id"] == 100
    assert "Advisory report" in github.comments[100]["body"]


def test_stale_write_reconciliation_preserves_newer_body(github: _GitHub) -> None:
    newer_body = f"{github_review_report._MARKER}\nNewer report"

    def update_from_other_publisher(method: str, comment_id: int) -> None:
        github.head = "d" * 40
        github.comments[comment_id]["body"] = newer_body

    github.after_write = update_from_other_publisher
    with pytest.raises(WorkspaceReaderError, match="no longer matches") as error:
        _publish()
    assert error.value.status == 409
    assert github.writes == [("POST", 100)]
    assert github.comments[100]["body"] == newer_body
