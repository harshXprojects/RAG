import base64
import os
import re
from pathlib import Path
import requests
from dotenv import load_dotenv

load_dotenv(override=True)

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
TARGET_REPOS = [r.strip() for r in os.getenv("GITHUB_REPOS", "").split(",") if r.strip()]

MAX_REPOS = 10        # Used if GITHUB_REPOS is left blank
COMMIT_LIMIT = 30     # Recent commits per repo
ISSUE_LIMIT = 15      # Recent issues & PRs per repo
MAX_README_CHARS = 4000

OUTPUT_DIR = Path(__file__).parent.parent / "knowledge-base" / "github"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

SECRET_PATTERNS = [
    (r"sk-[A-Za-z0-9\-_]{20,}", "[REDACTED_OPENAI_KEY]"),
    (r"ghp_[A-Za-z0-9]{20,}", "[REDACTED_GH_TOKEN]"),
    (r"github_pat_[A-Za-z0-9_]{20,}", "[REDACTED_GH_TOKEN]"),
    (r"AIza[0-9A-Za-z\-_]{35}", "[REDACTED_GOOGLE_KEY]"),
    (r"(?i)(password|secret|api_key|token)\s*[:=]\s*['\"]?[^\s'\"]{6,}", r"\1=[REDACTED]"),
]


def scrub_secrets(text: str) -> str:
    for pattern, repl in SECRET_PATTERNS:
        text = re.sub(pattern, repl, text)
    return text


def make_session() -> requests.Session:
    if not GITHUB_TOKEN:
        raise ValueError("Set GITHUB_TOKEN in your .env file first.")
    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    return session


def get_repos(session: requests.Session) -> list[dict]:
    resp = session.get(
        "https://api.github.com/user/repos",
        params={"sort": "pushed", "direction": "desc", "per_page": 100, "affiliation": "owner,collaborator"},
        timeout=20,
    )
    resp.raise_for_status()
    repos = resp.json()

    if TARGET_REPOS:
        wanted = {name.lower() for name in TARGET_REPOS}
        return [r for r in repos if r["name"].lower() in wanted or r["full_name"].lower() in wanted]
    return repos[:MAX_REPOS]


def get_readme(session: requests.Session, full_name: str) -> str:
    resp = session.get(f"https://api.github.com/repos/{full_name}/readme", timeout=20)
    if resp.status_code != 200:
        return ""
    encoded = resp.json().get("content", "")
    try:
        text = base64.b64decode(encoded).decode("utf-8", errors="ignore")
    except Exception:
        return ""
    return scrub_secrets(text.strip())[:MAX_README_CHARS]


def get_commits(session: requests.Session, full_name: str) -> list[str]:
    resp = session.get(
        f"https://api.github.com/repos/{full_name}/commits",
        params={"per_page": COMMIT_LIMIT},
        timeout=20,
    )
    if resp.status_code != 200:  # e.g. 409 for an empty repo
        return []
    lines = []
    for c in resp.json():
        sha = c.get("sha", "")[:7]
        commit = c.get("commit", {})
        author = commit.get("author", {}).get("name", "unknown")
        date = commit.get("author", {}).get("date", "")[:10]
        msg = scrub_secrets(commit.get("message", "").strip().replace("\n", " | "))
        lines.append(f"- `{sha}` ({date}, {author}): {msg}")
    return lines


def get_issues_and_prs(session: requests.Session, full_name: str) -> list[str]:
    resp = session.get(
        f"https://api.github.com/repos/{full_name}/issues",
        params={"state": "all", "sort": "updated", "per_page": ISSUE_LIMIT},
        timeout=20,
    )
    if resp.status_code != 200:
        return []
    lines = []
    for item in resp.json():
        kind = "PR" if "pull_request" in item else "Issue"
        num = item.get("number")
        state = item.get("state", "")
        title = scrub_secrets(item.get("title", "").strip())
        updated = item.get("updated_at", "")[:10]
        body = scrub_secrets((item.get("body") or "").strip())[:300].replace("\n", " ")
        entry = f"- [{kind} #{num} | {state} | {updated}] **{title}**"
        if body:
            entry += f" — {body}"
        lines.append(entry)
    return lines


def slugify(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-")


def sync_github_to_markdown():
    session = make_session()
    repos = get_repos(session)
    print(f"Found {len(repos)} repositories to sync...")

    for repo in repos:
        full_name = repo["full_name"]
        name = repo["name"]
        print(f"Syncing {full_name}...")

        readme = get_readme(session, full_name)
        commits = get_commits(session, full_name)
        issues = get_issues_and_prs(session, full_name)

        sections = [
            f"# GitHub Repository: {full_name}\n\n"
            f"- **URL:** {repo.get('html_url', '')}\n"
            f"- **Visibility:** {'Private' if repo.get('private') else 'Public'}\n"
            f"- **Primary Language:** {repo.get('language') or 'N/A'}\n"
            f"- **Default Branch:** {repo.get('default_branch', 'main')}\n"
            f"- **Last Pushed:** {(repo.get('pushed_at') or '')[:10]}\n"
            f"- **Description:** {scrub_secrets(repo.get('description') or 'No description')}\n"
        ]

        if readme:
            sections.append(f"## README\n\n{readme}\n")
        if commits:
            sections.append("## Recent Commits\n\n" + "\n".join(commits) + "\n")
        if issues:
            sections.append("## Recent Issues & Pull Requests\n\n" + "\n".join(issues) + "\n")

        filepath = OUTPUT_DIR / f"{slugify(name)}.md"
        filepath.write_text("\n---\n\n".join(sections), encoding="utf-8")

    print(f"Saved {len(repos)} repository summaries to {OUTPUT_DIR}")


if __name__ == "__main__":
    sync_github_to_markdown()