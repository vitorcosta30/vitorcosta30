#!/usr/bin/env python3
"""Select public portfolio repositories and build archived-repo exclusions.

Uses STATS_TOKEN when provided to inspect owned public and private repositories.
Without it, only public repositories are available. Private repository names are
masked in Actions logs before they are included in the stats-card options.
"""

from __future__ import annotations

import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

USERNAME = "vitorcosta30"
PROFILE_REPOSITORY = "vitorcosta30"
API_ROOT = "https://api.github.com"
PER_PAGE = 100
MAX_FEATURED = 3


def github_request(url: str, token: str | None) -> tuple[list[dict[str, Any]], dict[str, str]]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "vitorcosta30-profile-maintenance",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8"))
        response_headers = {key.lower(): value for key, value in response.headers.items()}

    if not isinstance(payload, list):
        raise RuntimeError("GitHub API returned an unexpected repository-list response.")
    return payload, response_headers


def fetch_owned_repositories(token: str | None) -> list[dict[str, Any]]:
    """Fetch every owned repository, following pagination."""
    repositories: list[dict[str, Any]] = []
    page = 1

    while True:
        if token:
            query = urllib.parse.urlencode({
                "affiliation": "owner",
                "visibility": "all",
                "sort": "pushed",
                "direction": "desc",
                "per_page": PER_PAGE,
                "page": page,
            })
            url = f"{API_ROOT}/user/repos?{query}"
        else:
            query = urllib.parse.urlencode({
                "type": "owner",
                "sort": "pushed",
                "direction": "desc",
                "per_page": PER_PAGE,
                "page": page,
            })
            url = f"{API_ROOT}/users/{USERNAME}/repos?{query}"

        batch, _ = github_request(url, token)
        repositories.extend(batch)
        if len(batch) < PER_PAGE:
            break
        page += 1

    return repositories


def parse_github_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def project_score(repository: dict[str, Any], now: datetime | None = None) -> float:
    """Balance recent activity with stars, forks and basic project metadata."""
    now = now or datetime.now(timezone.utc)
    pushed_at = parse_github_timestamp(repository.get("pushed_at"))
    if pushed_at is None:
        pushed_at = parse_github_timestamp(repository.get("created_at"))
    age_days = max(0.0, (now - pushed_at).total_seconds() / 86400) if pushed_at else 3650.0

    stars = max(0, int(repository.get("stargazers_count") or 0))
    forks = max(0, int(repository.get("forks_count") or 0))
    topics = repository.get("topics") or []

    popularity_score = 1.8 * math.log1p(stars) + 1.1 * math.log1p(forks)
    activity_score = 4.0 * math.exp(-age_days / 365.0)
    metadata_score = (0.45 if repository.get("description") else 0.0)
    metadata_score += min(len(topics), 5) * 0.08
    metadata_score += 0.15 if repository.get("homepage") else 0.0

    return popularity_score + activity_score + metadata_score


def select_featured_repositories(
    repositories: list[dict[str, Any]], now: datetime | None = None
) -> list[dict[str, Any]]:
    candidates = [
        repository
        for repository in repositories
        if repository.get("owner", {}).get("login", USERNAME).lower() == USERNAME.lower()
        and not repository.get("private", False)
        and not repository.get("archived", False)
        and not repository.get("fork", False)
        and not repository.get("disabled", False)
        and int(repository.get("size") or 0) > 0
        and repository.get("name", "").lower() != PROFILE_REPOSITORY.lower()
    ]

    candidates.sort(
        key=lambda repository: (
            project_score(repository, now),
            parse_github_timestamp(repository.get("pushed_at")) or datetime.min.replace(tzinfo=timezone.utc),
            int(repository.get("stargazers_count") or 0),
        ),
        reverse=True,
    )
    return candidates[:MAX_FEATURED]


def update_readme(featured: list[dict[str, Any]]) -> None:
    readme_path = Path("README.md")
    if not readme_path.exists():
        raise RuntimeError("README.md was not found in the repository root.")

    content = readme_path.read_text(encoding="utf-8")
    start_marker = "<!-- AUTO-FEATURED-PROJECTS:START -->"
    end_marker = "<!-- AUTO-FEATURED-PROJECTS:END -->"
    if start_marker not in content or end_marker not in content:
        raise RuntimeError("README.md is missing the automatic featured-project markers.")

    if featured:
        cards = ['<div align="center">']
        for index, repository in enumerate(featured, start=1):
            name = repository["name"]
            url = repository["html_url"]
            escaped_name = name.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
            cards.append(
                f'  <a href="{url}"><img src="./profile/featured-{index}.svg" '
                f'alt="{escaped_name} repository card" width="49%" /></a>'
            )
        cards.append("</div>")
        cards.append("")
        cards.append(
            '<p align="center"><sub>Automatically selected from non-archived public '
            'repositories using recent activity, stars, forks and project metadata.</sub></p>'
        )
        replacement = "\n".join(cards)
    else:
        replacement = (
            '<p align="center"><i>No eligible public repositories were found. '
            'The selection updates automatically as projects change.</i></p>'
        )

    before, remainder = content.split(start_marker, 1)
    _, after = remainder.split(end_marker, 1)
    updated = before + start_marker + "\n" + replacement + "\n" + end_marker + after
    readme_path.write_text(updated, encoding="utf-8")


def mask_private_repository_names(repositories: list[dict[str, Any]]) -> None:
    """Prevent private repository names from appearing in Actions logs."""
    for repository in repositories:
        if repository.get("private") and repository.get("archived"):
            name = repository.get("name")
            if name:
                print(f"::add-mask::{name}")


def remove_old_featured_cards() -> None:
    profile_dir = Path("profile")
    profile_dir.mkdir(parents=True, exist_ok=True)
    for card in profile_dir.glob("featured-*.svg"):
        card.unlink()


def write_github_outputs(archived_names: list[str], featured: list[dict[str, Any]]) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        raise RuntimeError("GITHUB_OUTPUT is not set; run this script from GitHub Actions.")

    outputs = {"archived_repos": ",".join(sorted(set(archived_names)))}
    for index in range(1, MAX_FEATURED + 1):
        outputs[f"repo{index}"] = featured[index - 1]["name"] if len(featured) >= index else ""

    with open(output_path, "a", encoding="utf-8") as output:
        for name, value in outputs.items():
            output.write(f"{name}={value}\n")


def main() -> int:
    token = os.environ.get("STATS_TOKEN", "").strip() or None

    try:
        repositories = fetch_owned_repositories(token)
    except urllib.error.HTTPError as error:
        print(f"::error::GitHub API request failed with HTTP {error.code}.")
        return 1
    except (urllib.error.URLError, TimeoutError) as error:
        print(f"::error::Could not reach the GitHub API: {error}")
        return 1
    except Exception as error:  # Fail safely rather than silently using an incomplete list.
        print(f"::error::{error}")
        return 1

    archived_repositories = [repository for repository in repositories if repository.get("archived")]
    archived_names = [repository["name"] for repository in archived_repositories if repository.get("name")]
    mask_private_repository_names(archived_repositories)

    featured = select_featured_repositories(repositories)
    remove_old_featured_cards()
    update_readme(featured)
    write_github_outputs(archived_names, featured)

    visibility_note = "including private repositories" if token else "public repositories only"
    print(
        f"Inspected {len(repositories)} owned {visibility_note}; "
        f"excluded {len(archived_repositories)} archived repositories; "
        f"selected {len(featured)} featured public projects."
    )
    for index, repository in enumerate(featured, start=1):
        print(
            f"Featured #{index}: {repository['name']} "
            f"(stars={repository.get('stargazers_count', 0)}, "
            f"forks={repository.get('forks_count', 0)})"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
