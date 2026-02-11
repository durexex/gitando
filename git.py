#!/usr/bin/env python3
"""Count pull requests per author in a given period using the GitHub REST API."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def load_dotenv(path: str = ".env") -> None:
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError as exc:
        raise RuntimeError(f"Falha ao ler {path}: {exc}") from exc


def parse_date(value: str, end_of_day: bool = False) -> datetime:
    try:
        dt = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Data invalida: '{value}'. Use o formato YYYY-MM-DD."
        ) from exc
    if end_of_day:
        dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
    return dt


def iso_to_dt(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def parse_github_dt(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(
            timezone.utc
        )
    except ValueError:
        return iso_to_dt(value)


def dt_to_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def per_page_size() -> int:
    raw = os.getenv("GITHUB_PER_PAGE", "50")
    try:
        value = int(raw)
    except ValueError:
        return 50
    return max(1, min(value, 100))


def normalize_commit_branches(value: Iterable[str] | str | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",")]
    else:
        items = [str(part).strip() for part in value]
    return [item for item in items if item]


def debug_enabled() -> bool:
    return os.getenv("GITHUB_DEBUG", "1") != "0"


def log_debug(url: str, payload: str, status: int | None = None) -> None:
    if not debug_enabled():
        return
    status_info = f" status={status}" if status is not None else ""
    print(f"[DEBUG] URL:{status_info} {url}", file=sys.stderr)
    print(f"[DEBUG] Payload: {payload}", file=sys.stderr)


def build_headers(token: str | None) -> Dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def build_search_headers(token: str | None) -> Dict[str, str]:
    headers = build_headers(token)
    headers["Accept"] = "application/vnd.github+json,application/vnd.github.cloak-preview+json"
    return headers


def resolve_token(token: str | None) -> str | None:
    return token or os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")


def fetch_json(
    url: str,
    headers: Dict[str, str],
    *,
    allowed_statuses: set[int] | None = None,
) -> Tuple[int, Dict[str, str], Iterable[dict]]:
    attempt = 0
    backoff = 1.0
    max_retries = 5

    while True:
        attempt += 1
        req = Request(url, headers=headers)
        try:
            with urlopen(req) as resp:
                raw = resp.read().decode("utf-8")
                log_debug(url, raw, resp.status)
                data = json.loads(raw)
                return resp.status, dict(resp.headers), data
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            status = exc.code
            resp_headers = dict(exc.headers)
            log_debug(url, body, status)

            if allowed_statuses and status in allowed_statuses:
                return status, resp_headers, []

            if status == 409:
                try:
                    payload = json.loads(body)
                except json.JSONDecodeError:
                    payload = {}
                message = str(payload.get("message", ""))
                if "Git Repository is empty" in message:
                    return status, resp_headers, []

            message = ""
            try:
                payload = json.loads(body)
                message = str(payload.get("message", ""))
            except json.JSONDecodeError:
                message = body

            retry_after = resp_headers.get("Retry-After")
            reset_header = resp_headers.get("X-RateLimit-Reset")
            remaining = resp_headers.get("X-RateLimit-Remaining")
            is_rate_limit = status == 403 and (
                remaining == "0" or "rate limit" in message.lower()
            )

            if is_rate_limit:
                wait_seconds = None
                reset_dt = None

                if retry_after:
                    try:
                        wait_seconds = int(retry_after)
                    except ValueError:
                        wait_seconds = None

                if wait_seconds is None and reset_header and reset_header.isdigit():
                    reset_dt = datetime.fromtimestamp(int(reset_header), tz=timezone.utc)
                    now = datetime.now(timezone.utc)
                    wait_seconds = max(0, int((reset_dt - now).total_seconds()) + 1)

                if wait_seconds is None:
                    wait_seconds = int(min(60, backoff))

                if reset_dt is None:
                    reset_dt = datetime.now(timezone.utc) + timedelta(seconds=wait_seconds)

                local_reset = reset_dt.astimezone()
                print(
                    "Rate limit atingido. "
                    f"Reset em {local_reset.strftime('%Y-%m-%d %H:%M:%S %z')} "
                    f"(aguardando {wait_seconds}s).",
                    file=sys.stderr,
                )
                time.sleep(wait_seconds)
                backoff = min(backoff * 2, 60.0)
                continue

            if status in {429, 500, 502, 503, 504} and attempt <= max_retries:
                time.sleep(backoff)
                backoff = min(backoff * 2, 60.0)
                continue

            raise RuntimeError(f"HTTP {status} ao chamar {url}\n{body}") from exc
        except URLError as exc:
            if attempt <= max_retries:
                time.sleep(backoff)
                backoff = min(backoff * 2, 60.0)
                continue
            raise RuntimeError(f"Falha de rede ao chamar {url}: {exc.reason}") from exc


def iterate_pulls(base_url: str, repo: str, headers: Dict[str, str]) -> Iterable[dict]:
    page = 1
    per_page = per_page_size()
    while True:
        query = urlencode(
            {
                "state": "all",
                "sort": "created",
                "direction": "asc",
                "per_page": per_page,
                "page": page,
            }
        )
        url = f"{base_url}/repos/{repo}/pulls?{query}"
        status, resp_headers, data = fetch_json(url, headers)
        if status == 403 and resp_headers.get("X-RateLimit-Remaining") == "0":
            reset = resp_headers.get("X-RateLimit-Reset")
            if reset:
                reset_dt = datetime.fromtimestamp(int(reset), tz=timezone.utc)
                raise RuntimeError(
                    f"Rate limit atingido. Tente novamente apos {reset_dt.isoformat()}."
                )
            raise RuntimeError("Rate limit atingido.")
        if not data:
            break
        for pr in data:
            yield pr
        if len(data) < per_page:
            break
        page += 1
        time.sleep(0.1)


def iterate_pulls_updated(
    base_url: str, repo: str, headers: Dict[str, str], start: datetime
) -> Iterable[dict]:
    page = 1
    per_page = per_page_size()
    while True:
        query = urlencode(
            {
                "state": "all",
                "sort": "updated",
                "direction": "desc",
                "per_page": per_page,
                "page": page,
            }
        )
        url = f"{base_url}/repos/{repo}/pulls?{query}"
        status, resp_headers, data = fetch_json(url, headers)
        if status == 403 and resp_headers.get("X-RateLimit-Remaining") == "0":
            reset = resp_headers.get("X-RateLimit-Reset")
            if reset:
                reset_dt = datetime.fromtimestamp(int(reset), tz=timezone.utc)
                raise RuntimeError(
                    f"Rate limit atingido. Tente novamente apos {reset_dt.isoformat()}."
                )
            raise RuntimeError("Rate limit atingido.")
        if not data:
            break
        for pr in data:
            updated_at = parse_github_dt(pr["updated_at"])
            if updated_at < start:
                return
            yield pr
        if len(data) < per_page:
            break
        page += 1
        time.sleep(0.1)


def iterate_commits(
    base_url: str,
    repo: str,
    headers: Dict[str, str],
    start: datetime,
    end: datetime,
    branches: Iterable[str] | None = None,
) -> Iterable[dict]:
    target_branches = normalize_commit_branches(branches)
    if not target_branches:
        target_branches = list(iterate_branches(base_url, repo, headers))
        if debug_enabled():
            print(
                f"[DEBUG] Branches detectadas em {repo}: {', '.join(target_branches)}",
                file=sys.stderr,
            )
    seen_shas: set[str] = set()
    for branch in target_branches:
        page = 1
        per_page = per_page_size()
        while True:
            query = urlencode(
                {
                    "sha": branch,
                    "since": dt_to_iso(start),
                    "until": dt_to_iso(end),
                    "per_page": per_page,
                    "page": page,
                }
            )
            url = f"{base_url}/repos/{repo}/commits?{query}"
            status, resp_headers, data = fetch_json(
                url, headers, allowed_statuses={404, 422}
            )
            if status in {404, 422}:
                if debug_enabled():
                    print(
                        f"[DEBUG] Branch '{branch}' nao encontrada em {repo}.",
                        file=sys.stderr,
                    )
                break
            if status == 403 and resp_headers.get("X-RateLimit-Remaining") == "0":
                reset = resp_headers.get("X-RateLimit-Reset")
                if reset:
                    reset_dt = datetime.fromtimestamp(int(reset), tz=timezone.utc)
                    raise RuntimeError(
                        f"Rate limit atingido. Tente novamente apos {reset_dt.isoformat()}."
                    )
                raise RuntimeError("Rate limit atingido.")
            if not data:
                break
            for commit in data:
                sha = commit.get("sha")
                if sha and sha in seen_shas:
                    continue
                if sha:
                    seen_shas.add(sha)
                yield commit
            if len(data) < per_page:
                break
            page += 1
            time.sleep(0.1)

def iterate_repos(base_url: str, org: str, headers: Dict[str, str]) -> Iterable[dict]:
    page = 1
    per_page = per_page_size()
    while True:
        query = urlencode({"per_page": per_page, "page": page})
        url = f"{base_url}/orgs/{org}/repos?{query}"
        status, resp_headers, data = fetch_json(url, headers)
        if status == 403 and resp_headers.get("X-RateLimit-Remaining") == "0":
            reset = resp_headers.get("X-RateLimit-Reset")
            if reset:
                reset_dt = datetime.fromtimestamp(int(reset), tz=timezone.utc)
                raise RuntimeError(
                    f"Rate limit atingido. Tente novamente apos {reset_dt.isoformat()}."
                )
            raise RuntimeError("Rate limit atingido.")
        if not data:
            break
        for repo in data:
            yield repo
        if len(data) < per_page:
            break
        page += 1
        time.sleep(0.1)


def iterate_branches(base_url: str, repo: str, headers: Dict[str, str]) -> Iterable[str]:
    page = 1
    per_page = per_page_size()
    while True:
        query = urlencode({"per_page": per_page, "page": page})
        url = f"{base_url}/repos/{repo}/branches?{query}"
        status, resp_headers, data = fetch_json(url, headers)
        if status == 403 and resp_headers.get("X-RateLimit-Remaining") == "0":
            reset = resp_headers.get("X-RateLimit-Reset")
            if reset:
                reset_dt = datetime.fromtimestamp(int(reset), tz=timezone.utc)
                raise RuntimeError(
                    f"Rate limit atingido. Tente novamente apos {reset_dt.isoformat()}."
                )
            raise RuntimeError("Rate limit atingido.")
        if not data:
            break
        for branch in data:
            name = branch.get("name")
            if name:
                yield name
        if len(data) < per_page:
            break
        page += 1
        time.sleep(0.1)


def iterate_commits_search(
    base_url: str,
    repo: str,
    headers: Dict[str, str],
    start: datetime,
    end: datetime,
    author: str | None = None,
) -> Iterable[dict]:
    start_date = start.strftime("%Y-%m-%d")
    end_date = end.strftime("%Y-%m-%d")
    query_parts = [f"repo:{repo}", f"author-date:{start_date}..{end_date}"]
    if author:
        query_parts.append(f"author:{author}")
    query = " ".join(query_parts)

    page = 1
    per_page = per_page_size()
    total_count: int | None = None
    search_headers = build_search_headers(None)
    if "Authorization" in headers:
        search_headers["Authorization"] = headers["Authorization"]

    while True:
        params = {"q": query, "per_page": per_page, "page": page}
        url = f"{base_url}/search/commits?{urlencode(params)}"
        status, resp_headers, data = fetch_json(url, search_headers, allowed_statuses={422})
        if status == 422:
            break
        if status == 403 and resp_headers.get("X-RateLimit-Remaining") == "0":
            reset = resp_headers.get("X-RateLimit-Reset")
            if reset:
                reset_dt = datetime.fromtimestamp(int(reset), tz=timezone.utc)
                raise RuntimeError(
                    f"Rate limit atingido. Tente novamente apos {reset_dt.isoformat()}."
                )
            raise RuntimeError("Rate limit atingido.")
        if not isinstance(data, dict):
            break
        if total_count is None:
            total_count = data.get("total_count")
            if total_count and total_count > 1000 and debug_enabled():
                print(
                    f"[DEBUG] Search API limitou resultados em {repo} (total_count={total_count}).",
                    file=sys.stderr,
                )
        items = data.get("items") or []
        if not items:
            break
        for item in items:
            yield item
        if len(items) < per_page or page >= 10:
            break
        page += 1
        time.sleep(0.1)


def iterate_commits_author_fallback(
    base_url: str,
    repo: str,
    headers: Dict[str, str],
    start: datetime,
    end: datetime,
    branches: Iterable[str] | None = None,
) -> Iterable[dict]:
    target_branches = normalize_commit_branches(branches)
    if not target_branches:
        target_branches = list(iterate_branches(base_url, repo, headers))
        if debug_enabled():
            print(
                f"[DEBUG] Branches detectadas em {repo}: {', '.join(target_branches)}",
                file=sys.stderr,
            )
    seen_shas: set[str] = set()
    for branch in target_branches:
        page = 1
        per_page = per_page_size()
        while True:
            query = urlencode({"sha": branch, "per_page": per_page, "page": page})
            url = f"{base_url}/repos/{repo}/commits?{query}"
            status, resp_headers, data = fetch_json(
                url, headers, allowed_statuses={404, 422}
            )
            if status in {404, 422}:
                if debug_enabled():
                    print(
                        f"[DEBUG] Branch '{branch}' nao encontrada em {repo}.",
                        file=sys.stderr,
                    )
                break
            if status == 403 and resp_headers.get("X-RateLimit-Remaining") == "0":
                reset = resp_headers.get("X-RateLimit-Reset")
                if reset:
                    reset_dt = datetime.fromtimestamp(int(reset), tz=timezone.utc)
                    raise RuntimeError(
                        f"Rate limit atingido. Tente novamente apos {reset_dt.isoformat()}."
                    )
                raise RuntimeError("Rate limit atingido.")
            if not data:
                break
            stop_branch = False
            for commit in data:
                sha = commit.get("sha")
                if sha and sha in seen_shas:
                    continue
                if sha:
                    seen_shas.add(sha)

                commit_info = commit.get("commit") or {}
                committer_info = commit_info.get("committer") or {}
                committer_raw = committer_info.get("date")
                if committer_raw:
                    committer_dt = parse_github_dt(committer_raw)
                    if committer_dt < start:
                        author_info = commit_info.get("author") or {}
                        author_raw = author_info.get("date")
                        if author_raw:
                            author_dt = parse_github_dt(author_raw)
                            if author_dt >= start and author_dt <= end:
                                yield commit
                        stop_branch = True
                        break

                yield commit
            if stop_branch or len(data) < per_page:
                break
            page += 1
            time.sleep(0.1)


def iterate_commits_author(
    base_url: str,
    repo: str,
    headers: Dict[str, str],
    start: datetime,
    end: datetime,
    author: str | None = None,
    branches: Iterable[str] | None = None,
) -> Iterable[dict]:
    yielded = False
    for commit in iterate_commits_search(base_url, repo, headers, start, end, author):
        yielded = True
        yield commit
    if not yielded:
        if debug_enabled():
            print(
                f"[DEBUG] Search API sem resultados em {repo}; usando fallback por branches.",
                file=sys.stderr,
            )
        for commit in iterate_commits_author_fallback(
            base_url, repo, headers, start, end, branches
        ):
            yield commit


def iterate_reviews(
    base_url: str, repo: str, pr_number: int, headers: Dict[str, str]
) -> Iterable[dict]:
    page = 1
    per_page = per_page_size()
    while True:
        query = urlencode({"per_page": per_page, "page": page})
        url = f"{base_url}/repos/{repo}/pulls/{pr_number}/reviews?{query}"
        status, resp_headers, data = fetch_json(url, headers)
        if status == 403 and resp_headers.get("X-RateLimit-Remaining") == "0":
            reset = resp_headers.get("X-RateLimit-Reset")
            if reset:
                reset_dt = datetime.fromtimestamp(int(reset), tz=timezone.utc)
                raise RuntimeError(
                    f"Rate limit atingido. Tente novamente apos {reset_dt.isoformat()}."
                )
            raise RuntimeError("Rate limit atingido.")
        if not data:
            break
        for review in data:
            yield review
        if len(data) < per_page:
            break
        page += 1
        time.sleep(0.1)


def iterate_issue_comments(
    base_url: str, repo: str, pr_number: int, headers: Dict[str, str]
) -> Iterable[dict]:
    page = 1
    per_page = per_page_size()
    while True:
        query = urlencode({"per_page": per_page, "page": page})
        url = f"{base_url}/repos/{repo}/issues/{pr_number}/comments?{query}"
        status, resp_headers, data = fetch_json(url, headers)
        if status == 403 and resp_headers.get("X-RateLimit-Remaining") == "0":
            reset = resp_headers.get("X-RateLimit-Reset")
            if reset:
                reset_dt = datetime.fromtimestamp(int(reset), tz=timezone.utc)
                raise RuntimeError(
                    f"Rate limit atingido. Tente novamente apos {reset_dt.isoformat()}."
                )
            raise RuntimeError("Rate limit atingido.")
        if not data:
            break
        for comment in data:
            yield comment
        if len(data) < per_page:
            break
        page += 1
        time.sleep(0.1)

def count_prs_by_user(
    pulls: Iterable[dict], start: datetime, end: datetime
) -> Counter:
    counts: Counter = Counter()
    for pr in pulls:
        created_at = iso_to_dt(pr["created_at"])
        if created_at < start:
            continue
        if created_at > end:
            break
        user = pr.get("user") or {}
        login = user.get("login", "unknown")
        counts[login] += 1
    return counts


def count_prs_for_user(
    pulls: Iterable[dict], start: datetime, end: datetime, user: str
) -> int:
    target = user.lower()
    total = 0
    for pr in pulls:
        created_at = iso_to_dt(pr["created_at"])
        if created_at < start:
            continue
        if created_at > end:
            break
        login = (pr.get("user") or {}).get("login") or ""
        if login.lower() == target:
            total += 1
    return total


def count_commits_by_user(
    commits: Iterable[dict], start: datetime, end: datetime, commit_mode: str
) -> Counter:
    counts: Counter = Counter()
    for commit in commits:
        commit_info = commit.get("commit") or {}
        if commit_mode == "author":
            identity_info = commit_info.get("author") or {}
            user_info = commit.get("author") or {}
        else:
            identity_info = commit_info.get("committer") or {}
            user_info = commit.get("committer") or {}
        date_raw = identity_info.get("date")
        if not date_raw:
            continue
        created_at = parse_github_dt(date_raw)
        if created_at < start or created_at > end:
            continue
        login = user_info.get("login") or identity_info.get("name") or "unknown"
        counts[login] += 1
    return counts


def count_commits_for_user(
    commits: Iterable[dict], start: datetime, end: datetime, user: str, commit_mode: str
) -> int:
    target = user.lower()
    total = 0
    for commit in commits:
        commit_info = commit.get("commit") or {}
        if commit_mode == "author":
            identity_info = commit_info.get("author") or {}
            user_info = commit.get("author") or {}
        else:
            identity_info = commit_info.get("committer") or {}
            user_info = commit.get("committer") or {}
        date_raw = identity_info.get("date")
        if not date_raw:
            continue
        created_at = parse_github_dt(date_raw)
        if created_at < start or created_at > end:
            continue
        login = user_info.get("login")
        name = identity_info.get("name")
        if (login and login.lower() == target) or (name and name.lower() == target):
            total += 1
    return total


def count_reviews_by_user(
    base_url: str,
    repo: str,
    headers: Dict[str, str],
    start: datetime,
    end: datetime,
) -> Counter:
    counts: Counter = Counter()
    for pr in iterate_pulls_updated(base_url, repo, headers, start):
        pr_number = pr.get("number")
        if not pr_number:
            continue
        seen_users: set[str] = set()
        for review in iterate_reviews(base_url, repo, pr_number, headers):
            submitted_at = review.get("submitted_at")
            if not submitted_at:
                continue
            created_at = parse_github_dt(submitted_at)
            if created_at < start or created_at > end:
                continue
            user_info = review.get("user") or {}
            login = user_info.get("login", "unknown")
            if login in seen_users:
                continue
            seen_users.add(login)
            counts[login] += 1
    return counts


def count_reviews_for_user(
    base_url: str,
    repo: str,
    headers: Dict[str, str],
    start: datetime,
    end: datetime,
    user: str,
) -> int:
    target = user.lower()
    total = 0
    for pr in iterate_pulls_updated(base_url, repo, headers, start):
        pr_number = pr.get("number")
        if not pr_number:
            continue
        for review in iterate_reviews(base_url, repo, pr_number, headers):
            submitted_at = review.get("submitted_at")
            if not submitted_at:
                continue
            created_at = parse_github_dt(submitted_at)
            if created_at < start or created_at > end:
                continue
            user_info = review.get("user") or {}
            login = user_info.get("login", "")
            if login.lower() == target:
                total += 1
                break
    return total


def count_comments_by_user(
    base_url: str,
    repo: str,
    headers: Dict[str, str],
    start: datetime,
    end: datetime,
) -> Counter:
    counts: Counter = Counter()
    for pr in iterate_pulls_updated(base_url, repo, headers, start):
        pr_number = pr.get("number")
        if not pr_number:
            continue
        for comment in iterate_issue_comments(base_url, repo, pr_number, headers):
            created_raw = comment.get("created_at")
            if not created_raw:
                continue
            created_at = parse_github_dt(created_raw)
            if created_at < start or created_at > end:
                continue
            user_info = comment.get("user") or {}
            login = user_info.get("login", "unknown")
            counts[login] += 1
    return counts


def count_comments_for_user(
    base_url: str,
    repo: str,
    headers: Dict[str, str],
    start: datetime,
    end: datetime,
    user: str,
) -> int:
    target = user.lower()
    total = 0
    for pr in iterate_pulls_updated(base_url, repo, headers, start):
        pr_number = pr.get("number")
        if not pr_number:
            continue
        for comment in iterate_issue_comments(base_url, repo, pr_number, headers):
            created_raw = comment.get("created_at")
            if not created_raw:
                continue
            created_at = parse_github_dt(created_raw)
            if created_at < start or created_at > end:
                continue
            user_info = comment.get("user") or {}
            login = user_info.get("login", "")
            if login.lower() == target:
                total += 1
    return total


def iter_target_repos(
    base_url: str,
    repo: str | None,
    org: str | None,
    headers: Dict[str, str],
) -> Iterable[str]:
    if repo:
        yield repo
        return
    for repo_info in iterate_repos(base_url, org, headers):
        full_name = repo_info.get("full_name")
        if full_name:
            yield full_name


def get_counts_by_repo_for_user(
    *,
    repo: str | None,
    org: str | None,
    start: datetime,
    end: datetime,
    kind: str,
    commit_mode: str,
    commit_branches: Iterable[str] | str | None = None,
    token: str | None,
    base_url: str,
    user: str,
) -> Counter:
    if not repo and not org:
        raise ValueError("Informe repo ou org.")
    if repo and org:
        raise ValueError("Informe apenas repo ou org.")

    resolved_token = resolve_token(token)
    headers = build_headers(resolved_token)
    base_url = base_url.rstrip("/")

    if kind not in {"prs", "commits", "reviews", "comments"}:
        raise ValueError("Tipo invalido. Use prs, commits, reviews ou comments.")
    if commit_mode not in {"author", "committer"}:
        raise ValueError("Commit mode invalido. Use author ou committer.")

    counts: Counter = Counter()
    target_branches = normalize_commit_branches(commit_branches)
    for repo_name in iter_target_repos(base_url, repo, org, headers):
        if kind == "prs":
            pulls = iterate_pulls(base_url, repo_name, headers)
            total = count_prs_for_user(pulls, start, end, user)
        elif kind == "commits":
            if commit_mode == "author":
                commits = iterate_commits_author(
                    base_url, repo_name, headers, start, end, author=user, branches=target_branches
                )
            else:
                commits = iterate_commits(
                    base_url, repo_name, headers, start, end, target_branches
                )
            total = count_commits_for_user(commits, start, end, user, commit_mode)
        elif kind == "reviews":
            total = count_reviews_for_user(base_url, repo_name, headers, start, end, user)
        else:
            total = count_comments_for_user(base_url, repo_name, headers, start, end, user)
        if total:
            counts[repo_name] = total
    return counts


def get_counts(
    *,
    repo: str | None,
    org: str | None,
    start: datetime,
    end: datetime,
    kind: str = "prs",
    commit_mode: str = "committer",
    commit_branches: Iterable[str] | str | None = None,
    token: str | None,
    base_url: str,
) -> Counter:
    if not repo and not org:
        raise ValueError("Informe repo ou org.")
    if repo and org:
        raise ValueError("Informe apenas repo ou org.")

    resolved_token = resolve_token(token)
    headers = build_headers(resolved_token)
    base_url = base_url.rstrip("/")

    if kind not in {"prs", "commits", "reviews", "comments"}:
        raise ValueError("Tipo invalido. Use prs, commits, reviews ou comments.")
    if commit_mode not in {"author", "committer"}:
        raise ValueError("Commit mode invalido. Use author ou committer.")

    counts: Counter = Counter()
    target_branches = normalize_commit_branches(commit_branches)
    for repo_name in iter_target_repos(base_url, repo, org, headers):
        if kind == "prs":
            pulls = iterate_pulls(base_url, repo_name, headers)
            counts.update(count_prs_by_user(pulls, start, end))
        elif kind == "commits":
            if commit_mode == "author":
                commits = iterate_commits_author(
                    base_url, repo_name, headers, start, end, branches=target_branches
                )
            else:
                commits = iterate_commits(
                    base_url, repo_name, headers, start, end, target_branches
                )
            counts.update(count_commits_by_user(commits, start, end, commit_mode))
        elif kind == "reviews":
            counts.update(count_reviews_by_user(base_url, repo_name, headers, start, end))
        else:
            counts.update(count_comments_by_user(base_url, repo_name, headers, start, end))
    return counts


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="Conta PRs, commits, reviews ou comentarios por autor no GitHub."
    )
    parser.add_argument(
        "--repo", help="Repositorio no formato owner/name (ex: Instivo/app)."
    )
    parser.add_argument(
        "--org",
        help="Organizacao do GitHub para buscar PRs em todos os repos (ex: Instivo).",
    )
    parser.add_argument(
        "--kind",
        default="prs",
        choices=["prs", "commits", "reviews", "comments"],
        help="Tipo de contagem: prs, commits, reviews, comments.",
    )
    parser.add_argument(
        "--commit-mode",
        default="committer",
        choices=["author", "committer"],
        help="Para commits, usar author ou committer.",
    )
    parser.add_argument("--start", required=True, type=parse_date, help="Data inicial YYYY-MM-DD.")
    parser.add_argument(
        "--end",
        required=True,
        type=lambda v: parse_date(v, end_of_day=True),
        help="Data final YYYY-MM-DD (inclusiva).",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN"),
        help="Token do GitHub (ou use GITHUB_TOKEN / GH_TOKEN).",
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("GITHUB_API_URL", "https://api.github.com"),
        help="Base da API GitHub (ex: https://api.github.com).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Saida em JSON (autor -> quantidade).",
    )
    args = parser.parse_args()

    if not args.repo and not args.org:
        print("Erro: informe --repo ou --org.", file=sys.stderr)
        return 2
    if args.repo and args.org:
        print("Erro: informe apenas --repo ou --org (nao ambos).", file=sys.stderr)
        return 2
    if args.start > args.end:
        print("Erro: --start deve ser menor ou igual a --end.", file=sys.stderr)
        return 2

    counts = get_counts(
        repo=args.repo,
        org=args.org,
        start=args.start,
        end=args.end,
        kind=args.kind,
        commit_mode=args.commit_mode,
        token=args.token,
        base_url=args.base_url,
    )

    if args.json:
        print(json.dumps(dict(counts), ensure_ascii=True, indent=2))
        return 0

    if not counts:
        print("Nenhum registro encontrado no periodo informado.")
        return 0

    width = max(len(user) for user in counts)
    print("usuario".ljust(width), args.kind)
    print("-" * width, "---")
    for user, qty in counts.most_common():
        print(user.ljust(width), qty)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
