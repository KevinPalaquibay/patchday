"""Minimal GitHub REST client: find the PR for a commit, post a comment."""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger("deployer.github")
API = "https://api.github.com"


class GitHub:
    def __init__(self, token: str, repo: str) -> None:
        self.repo = repo
        self.enabled = bool(token and repo)
        self.http = httpx.Client(
            base_url=API,
            timeout=10,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def pr_for_commit(self, sha: str) -> int | None:
        """Deploys run on push to main; find the merged PR that produced this commit."""
        if not self.enabled or not sha:
            return None
        resp = self.http.get(f"/repos/{self.repo}/commits/{sha}/pulls")
        if resp.status_code != 200 or not resp.json():
            return None
        return resp.json()[0]["number"]

    def comment(self, pr_number: int, body: str) -> str | None:
        if not self.enabled:
            log.info("GitHub not configured; would have commented on PR #%s", pr_number)
            return None
        resp = self.http.post(f"/repos/{self.repo}/issues/{pr_number}/comments", json={"body": body})
        if resp.status_code >= 300:
            log.warning("GitHub comment failed: %s %s", resp.status_code, resp.text[:200])
            return None
        return resp.json().get("html_url")
