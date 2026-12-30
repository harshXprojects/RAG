import os
import re
from collections import defaultdict
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(override=True)

# Optional: point to a custom history file in .env if you want to override auto-detection
CUSTOM_HISTORY_PATH = os.getenv("SHELL_HISTORY_PATH", "").strip()
MAX_COMMANDS_PER_CATEGORY = 80
MIN_CMD_LENGTH = 10

OUTPUT_DIR = Path(__file__).parent.parent / "knowledge-base" / "shell"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# Commands too trivial to be worth indexing
NOISE_PREFIXES = (
    "ls", "dir", "cd", "cls", "clear", "pwd", "exit", "history",
    "code .", "git status", "git diff", "git log", "git branch",
    "python --version", "pip list", "whoami", "echo ",
)

# Scrub keys, tokens, passwords, and DB connection strings before writing to disk
SECRET_PATTERNS = [
    (r"sk-[A-Za-z0-9\-_]{20,}", "[REDACTED_OPENAI_KEY]"),
    (r"ghp_[A-Za-z0-9]{20,}", "[REDACTED_GH_TOKEN]"),
    (r"github_pat_[A-Za-z0-9_]{20,}", "[REDACTED_GH_TOKEN]"),
    (r"AIza[0-9A-Za-z\-_]{35}", "[REDACTED_GOOGLE_KEY]"),
    (r"AKIA[0-9A-Z]{16}", "[REDACTED_AWS_KEY]"),
    (r"(?i)(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", r"\1[REDACTED_TOKEN]"),
    (r"://([^:\s/@]+):([^@\s/]+)@", r"://\1:[REDACTED]@"),
    (r"(?i)(--?(?:pass(?:word)?|token|secret|api[-_]?key)\s*[= ]\s*)['\"]?[^\s'\"]+", r"\1[REDACTED]"),
    (r"(?i)\b([A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASS|PWD)\s*=\s*)['\"]?[^\s'\"]+", r"\1[REDACTED]"),
]

# Group commands into clean topic files so ingest.py's LLM chunker gets focused context
CATEGORIES = {
    "git": ("git ", "gh "),
    "python": ("python", "py ", "pip", "uv ", "pytest", "uvicorn", "streamlit", "conda", "poetry", ".venv"),
    "docker-devops": ("docker", "kubectl", "helm", "terraform", "ssh ", "scp ", "aws ", "gcloud ", "az "),
    "node-web": ("npm ", "npx ", "yarn ", "pnpm ", "node ", "vite", "next ", "bun "),
    "media-files": ("ffmpeg", "ffprobe", "magick", "convert ", "yt-dlp", "curl ", "wget ", "tar ", "zip ", "unzip"),
    "databases": ("psql", "mysql", "mongosh", "sqlite3", "redis-cli", "prisma", "alembic"),
}


def find_history_files() -> list[tuple[str, Path]]:
    if CUSTOM_HISTORY_PATH:
        p = Path(CUSTOM_HISTORY_PATH).expanduser()
        return [("custom", p)] if p.exists() else []

    candidates = []
    appdata = os.getenv("APPDATA")
    if appdata:
        ps_hist = Path(appdata) / "Microsoft" / "Windows" / "PowerShell" / "PSReadLine" / "ConsoleHost_history.txt"
        candidates.append(("powershell", ps_hist))

    home = Path.home()
    candidates.extend([
        ("bash", home / ".bash_history"),
        ("zsh", home / ".zsh_history"),
    ])

    return [(shell, path) for shell, path in candidates if path.exists()]


def scrub_secrets(cmd: str) -> str:
    for pattern, repl in SECRET_PATTERNS:
        cmd = re.sub(pattern, repl, cmd)
    return cmd


def clean_line(raw: str, shell: str) -> str:
    line = raw.strip()
    if shell == "zsh" and line.startswith(":") and ";" in line:
        line = line.split(";", 1)[1].strip()
    return line


def is_noise(cmd: str) -> bool:
    if len(cmd) < MIN_CMD_LENGTH:
        return True
    low = cmd.lower()
    if any(low == n.strip() or low.startswith(n if n.endswith((" ", ".")) else n + " ") for n in NOISE_PREFIXES):
        return True
    # Drop pure navigation or trivial single-flag directory listings
    if re.match(r"^(cd|ls|dir|mkdir|rmdir|cls|clear)(\s+[^\s|&;]+)?$", low):
        return True
    return False


def categorize(cmd: str) -> str:
    low = cmd.lower()
    for category, prefixes in CATEGORIES.items():
        if any(low.startswith(p) or f" {p}" in low for p in prefixes):
            return category
    return "general"


def sync_shell_to_markdown():
    history_files = find_history_files()
    if not history_files:
        print("No shell history files found. Set SHELL_HISTORY_PATH in .env to specify one.")
        return

    # Keep the most recent occurrence of each unique command
    seen = set()
    categorized = defaultdict(list)

    for shell, path in history_files:
        print(f"Reading {shell} history from: {path}")
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()

        for raw in reversed(lines):
            cmd = clean_line(raw, shell)
            if not cmd or is_noise(cmd):
                continue
            safe_cmd = scrub_secrets(cmd)
            if safe_cmd in seen:
                continue
            seen.add(safe_cmd)
            cat = categorize(safe_cmd)
            if len(categorized[cat]) < MAX_COMMANDS_PER_CATEGORY:
                categorized[cat].append((shell, safe_cmd))

    written = 0
    for category, entries in categorized.items():
        # Reverse back so commands appear oldest -> newest inside each file
        entries.reverse()
        lines = [
            f"# Dev Memory: {category.replace('-', ' ').title()} Commands\n",
            "Cleaned command history from local terminals (secrets redacted). Useful for recalling flags, build fixes, and recurring CLI workflows.\n",
        ]
        for shell, cmd in entries:
            lines.append(f"- `[{shell}]` `{cmd}`")

        filepath = OUTPUT_DIR / f"{category}.md"
        filepath.write_text("\n".join(lines) + "\n", encoding="utf-8")
        written += 1

    print(f"Saved {len(seen)} unique commands across {written} files in {OUTPUT_DIR}")


if __name__ == "__main__":
    sync_shell_to_markdown()