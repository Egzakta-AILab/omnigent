"""Trusted-server publisher for the Studio advisory PR comment."""

import os
import re
from contextlib import suppress
from pathlib import Path
from typing import Any, TypeGuard

import httpx
import jwt
from filelock import FileLock
from filelock import Timeout as LockTimeout

from omnigent.process_logging import data_dir
from omnigent.runner.session_prs import PullRequestRef
from omnigent.server.github_app import mint_github_app_jwt
from omnigent.studio.credential_agent import protected_file
from omnigent.workspace_fs import WorkspaceReaderError

_MARKER = "<!-- omnigent-studio-review-report:v1 -->"
_FULL_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_PAGE_SIZE = 100
_MAX_PAGES = 20


def _unavailable() -> WorkspaceReaderError:
    return WorkspaceReaderError(
        503, "github_report_unavailable", "GitHub report publication could not be verified."
    )


def _get_object(response: httpx.Response) -> dict[str, Any]:
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise _unavailable()
    return data


def _positive_id(value: object) -> TypeGuard[int]:
    return type(value) is int and value > 0


class _GitHubReport:
    def __init__(
        self,
        client: httpx.Client,
        reference: PullRequestRef,
        github_repository_id: int,
        base_sha: str,
        head_sha: str,
    ) -> None:
        self.client = client
        self.reference = reference
        self.repository_id = github_repository_id
        self.repo = f"/repos/{reference.repository}"
        self.pull = f"{self.repo}/pulls/{reference.number}"
        self.comments = f"{self.repo}/issues/{reference.number}/comments"
        self.comment = f"{self.repo}/issues/comments"
        self.base_sha = base_sha
        self.head_sha = head_sha
        self.app_id = 0
        self.bot_login = ""
        self.bot_id = 0

    def authenticate(self, app_id: str, private_key: str) -> None:
        self.app_id = int(app_id)
        with_jwt = {"Authorization": f"Bearer {mint_github_app_jwt(app_id, private_key)}"}
        app = _get_object(self.client.get("/app", headers=with_jwt))
        slug = app.get("slug")
        if (
            app.get("id") != self.app_id
            or not isinstance(slug, str)
            or not re.fullmatch(r"[a-z0-9-]+", slug)
        ):
            raise _unavailable()
        self.bot_login = f"{slug}[bot]"
        installation = _get_object(self.client.get(f"{self.repo}/installation", headers=with_jwt))
        installation_id = installation.get("id")
        if not _positive_id(installation_id) or installation.get("app_id") != self.app_id:
            raise _unavailable()
        access = _get_object(
            self.client.post(
                f"/app/installations/{installation_id}/access_tokens",
                headers=with_jwt,
                json={
                    "repository_ids": [self.repository_id],
                    "permissions": {"pull_requests": "write"},
                },
            )
        )
        token = access.get("token")
        if not isinstance(token, str) or not token:
            raise _unavailable()
        self.client.headers["Authorization"] = f"Bearer {token}"
        bot = _get_object(self.client.get(f"/users/{slug}%5Bbot%5D"))
        bot_id = bot.get("id")
        if (
            bot.get("login") != self.bot_login
            or bot.get("type") != "Bot"
            or not _positive_id(bot_id)
        ):
            raise _unavailable()
        self.bot_id = bot_id

    def require_current_revision(self) -> None:
        current = _get_object(self.client.get(self.pull))
        repo = current["base"]["repo"]
        repository = repo["full_name"]
        if not isinstance(repository, str):
            raise _unavailable()
        if (
            current["number"] != self.reference.number
            or repo["id"] != self.repository_id
            or repository.casefold() != self.reference.repository.casefold()
            or current["state"] != "open"
            or current["base"]["sha"] != self.base_sha
            or current["head"]["sha"] != self.head_sha
        ):
            raise WorkspaceReaderError(
                409,
                "github_report_stale",
                "The open GitHub pull request no longer matches the captured revision.",
            )

    def owned_id(self, comment: object) -> int | None:
        if not isinstance(comment, dict):
            return None
        comment_id, body = comment.get("id"), comment.get("body")
        app, user = comment.get("performed_via_github_app"), comment.get("user")
        if not (
            _positive_id(comment_id)
            and isinstance(body, str)
            and body.split("\n", 1)[0] == _MARKER
            and isinstance(user, dict)
            and user.get("type") == "Bot"
            and user.get("id") == self.bot_id
            and user.get("login") == self.bot_login
        ):
            return None
        issue_url = comment.get("issue_url")
        if (
            (app is not None and (not isinstance(app, dict) or app.get("id") != self.app_id))
            or not isinstance(issue_url, str)
            or issue_url.casefold()
            != f"https://api.github.com{self.repo}/issues/{self.reference.number}".casefold()
        ):
            raise _unavailable()
        return comment_id

    def comment_url(self, comment_id: int) -> str:
        return f"{self.reference.url}#issuecomment-{comment_id}"

    def existing(self) -> dict[int, str]:
        owned: dict[int, str] = {}
        for page in range(1, _MAX_PAGES + 1):
            response = self.client.get(
                self.comments, params={"per_page": _PAGE_SIZE, "page": page}
            )
            response.raise_for_status()
            comments = response.json()
            if not isinstance(comments, list):
                raise _unavailable()
            for comment in comments:
                if (comment_id := self.owned_id(comment)) is not None:
                    owned[comment_id] = comment["body"]
            if "next" not in response.links and len(comments) < _PAGE_SIZE:
                return owned
        raise _unavailable()

    def reconcile_stale_write(self, comment_id: int, attempted_body: str) -> None:
        path = f"{self.comment}/{comment_id}"
        latest = self.client.get(path)
        if latest.status_code == 404:
            return
        current = _get_object(latest)
        if self.owned_id(current) != comment_id or current.get("body") != attempted_body:
            return
        # GitHub has no compare-and-swap on issue comment edits. All publishers
        # sharing a data directory use the same PR lock, including for recovery.
        expired = (
            f"{_MARKER}\n**Studio review superseded**\n\n"
            "The pull request changed during publication. A new review is required.\n\n"
            f"Base `{self.base_sha}` · Head `{self.head_sha}`"
        )
        updated = _get_object(self.client.patch(path, json={"body": expired}))
        if self.owned_id(updated) != comment_id or updated.get("body") != expired:
            raise _unavailable()

    def publish(self, body: str) -> dict[str, object]:
        self.require_current_revision()
        existing = self.existing()
        self.require_current_revision()
        if existing:
            comment_id = min(existing)
            if existing[comment_id] != body:
                # An ambiguous edit still goes through the ownership and revision readback.
                with suppress(httpx.HTTPError):
                    self.client.patch(
                        f"{self.comment}/{comment_id}", json={"body": body}
                    ).raise_for_status()
        else:
            try:
                created = _get_object(self.client.post(self.comments, json={"body": body}))
                comment_id = self.owned_id(created)
            except (httpx.HTTPError, ValueError):
                # A lost create response is ambiguous. Reconcile before any subsequent retry.
                existing = self.existing()
                matching = [key for key, value in existing.items() if value == body]
                comment_id = min(matching) if matching else None
            if comment_id is None:
                raise _unavailable()

        confirmed = _get_object(self.client.get(f"{self.comment}/{comment_id}"))
        try:
            self.require_current_revision()
        except WorkspaceReaderError as exc:
            if exc.code == "github_report_stale":
                self.reconcile_stale_write(comment_id, body)
            raise
        if self.owned_id(confirmed) != comment_id or confirmed.get("body") != body:
            raise _unavailable()
        for duplicate_id in sorted(existing.keys() - {comment_id}):
            duplicate_path = f"{self.comment}/{duplicate_id}"
            latest = self.client.get(duplicate_path)
            if latest.status_code == 404:
                continue
            duplicate = _get_object(latest)
            if (
                self.owned_id(duplicate) == duplicate_id
                and duplicate.get("body") == existing[duplicate_id]
            ):
                self.client.delete(duplicate_path).raise_for_status()
        return {"url": self.comment_url(comment_id), "comment_id": comment_id}


def publish_github_review_report(
    *, pr_url: str, github_repository_id: int, base_sha: str, head_sha: str, body: str
) -> dict[str, object]:
    """Upsert the installation's advisory comment for a captured GitHub PR revision."""
    try:
        reference = PullRequestRef.from_url(pr_url)
    except ValueError:
        raise WorkspaceReaderError(
            400, "github_report_input", "Invalid GitHub report target."
        ) from None
    if (
        reference.provider != "github"
        or reference.host != "github.com"
        or not _positive_id(github_repository_id)
        or not _FULL_SHA.fullmatch(base_sha)
        or not _FULL_SHA.fullmatch(head_sha)
        or not 1 <= len(body) <= 60_000
    ):
        raise WorkspaceReaderError(400, "github_report_input", "Invalid GitHub report target.")
    # Lead with the captured revisions even if a provider outage prevents reconciliation.
    report = (
        f"{_MARKER}\n**Studio review for this revision only**\n\n"
        f"Base `{base_sha}` · Head `{head_sha}`\n\n{body}"
    )
    app_id = os.environ.get("OMNIGENT_STUDIO_REPORT_GITHUB_APP_ID", "")
    key_path = os.environ.get("OMNIGENT_STUDIO_REPORT_GITHUB_APP_KEY_FILE", "")
    if not re.fullmatch(r"[1-9][0-9]{0,18}", app_id) or not key_path:
        raise _unavailable()
    try:
        lock_dir = data_dir() / "github" / "studio-report-locks"
        lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = FileLock(lock_dir / f"{github_repository_id}-{reference.number}.lock", timeout=3)
        with (
            lock,
            httpx.Client(
                base_url="https://api.github.com",
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                timeout=5,
                trust_env=False,
            ) as client,
        ):
            publisher = _GitHubReport(client, reference, github_repository_id, base_sha, head_sha)
            publisher.authenticate(app_id, protected_file(Path(key_path)))
            return publisher.publish(report)
    except (
        httpx.HTTPError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        jwt.PyJWTError,
        LockTimeout,
    ):
        raise _unavailable() from None
