import argparse
import base64
import hashlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

import fitz  # PyMuPDF
from dotenv import load_dotenv
from openai import OpenAI

try:
    from docx import Document as DocxDocument
except ImportError:
    DocxDocument = None

load_dotenv(override=True)

PROJECT_ROOT = Path(__file__).parent.parent
WATCH_DIR_CFG = os.getenv("WATCH_FOLDER", "dropzone").strip()
WATCH_DIR = Path(WATCH_DIR_CFG) if Path(WATCH_DIR_CFG).is_absolute() else PROJECT_ROOT / WATCH_DIR_CFG
OUTPUT_DIR = PROJECT_ROOT / "knowledge-base" / "files"
STATE_FILE = OUTPUT_DIR / ".sync_state.json"

WATCH_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

OPENAI_API_KEY = os.getenv("OPEN_API_KEY")
VISION_MODEL = os.getenv("VISION_MODEL", "openai/gpt-4o-mini")
BASE_URL = "https://api.airouter.in/v1"

# Safety cap so a 200-page scanned PDF doesn't burn through API credits
MAX_OCR_PAGES_PER_PDF = 15

IMAGE_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
TEXT_EXTS = {".txt", ".md", ".csv", ".json", ".log"}

SECRET_PATTERNS = [
    (r"sk-[A-Za-z0-9\-_]{20,}", "[REDACTED_OPENAI_KEY]"),
    (r"ghp_[A-Za-z0-9]{20,}", "[REDACTED_GH_TOKEN]"),
    (r"github_pat_[A-Za-z0-9_]{20,}", "[REDACTED_GH_TOKEN]"),
    (r"AIza[0-9A-Za-z\-_]{35}", "[REDACTED_GOOGLE_KEY]"),
    (r"(?i)(password|secret|api_key|token)\s*[:=]\s*['\"]?[^\s'\"]{6,}", r"\1=[REDACTED]"),
]

_client = None


def get_client() -> OpenAI:
    global _client
    if _client is None:
        if not OPENAI_API_KEY:
            raise ValueError("Set OPEN_API_KEY in your .env file for image/scanned PDF extraction.")
        _client = OpenAI(base_url=BASE_URL, api_key=OPENAI_API_KEY)
    return _client


def scrub_secrets(text: str) -> str:
    for pattern, repl in SECRET_PATTERNS:
        text = re.sub(pattern, repl, text)
    return text


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def slugify(rel_path: Path) -> str:
    raw = str(rel_path.with_suffix("")).replace("\\", "__").replace("/", "__")
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", raw).strip("-")[:80] or "file"


def analyze_image_bytes(img_bytes: bytes, mime_type: str, label: str) -> str:
    b64 = base64.b64encode(img_bytes).decode("utf-8")
    prompt = (
        f"You are extracting knowledge from '{label}' for a personal work RAG knowledge base.\n"
        "1. Transcribe all readable text accurately (clauses, totals, dates, error messages, code, labels).\n"
        "2. If it is a diagram, UI screenshot, or whiteboard photo, clearly describe the architecture, flow, arrows, and key relationships.\n"
        "3. Preserve tables using Markdown tables. Be factual and concise—do not invent unreadable details."
    )
    resp = get_client().chat.completions.create(
        model=VISION_MODEL,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                ],
            }
        ],
    )
    return scrub_secrets(resp.choices[0].message.content or "").strip()


def extract_pdf(path: Path) -> str:
    doc = fitz.open(path)
    pages_out = []
    ocr_count = 0

    for idx, page in enumerate(doc, 1):
        text = page.get_text("text").strip()
        if len(text) >= 40:
            pages_out.append(f"## Page {idx}\n\n{scrub_secrets(text)}")
        elif ocr_count < MAX_OCR_PAGES_PER_PDF:
            # Likely a scanned page or diagram-heavy slide -> render and run vision OCR
            ocr_count += 1
            print(f"  [Vision OCR] {path.name} page {idx}...")
            pix = page.get_pixmap(dpi=150)
            ocr_text = analyze_image_bytes(pix.tobytes("png"), "image/png", f"{path.name} (Page {idx})")
            pages_out.append(f"## Page {idx} (OCR / Visual)\n\n{ocr_text}")
        else:
            pages_out.append(f"## Page {idx}\n\n[Skipped OCR: exceeded {MAX_OCR_PAGES_PER_PDF}-page cap]")

    doc.close()
    return "\n\n---\n\n".join(pages_out)


def extract_docx(path: Path) -> str:
    if DocxDocument is None:
        raise ImportError("Install python-docx to parse .docx files: pip install python-docx")
    doc = DocxDocument(str(path))
    parts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        rows = [" | ".join(cell.text.strip().replace("\n", " ") for cell in row.cells) for row in table.rows]
        if rows:
            parts.append("\n".join(rows))
    return scrub_secrets("\n\n".join(parts))


def process_file(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return extract_pdf(path)
    if ext in IMAGE_MIMES:
        print(f"  [Vision] Analyzing {path.name}...")
        return analyze_image_bytes(path.read_bytes(), IMAGE_MIMES[ext], path.name)
    if ext == ".docx":
        return extract_docx(path)
    if ext in TEXT_EXTS:
        return scrub_secrets(path.read_text(encoding="utf-8", errors="ignore").strip())
    return None


def sync_once() -> int:
    state = load_state()
    updated = 0

    for path in sorted(WATCH_DIR.rglob("*")):
        if not path.is_file() or path.name.startswith(".") or path.name.startswith("~$"):
            continue

        ext = path.suffix.lower()
        if ext not in IMAGE_MIMES and ext not in TEXT_EXTS and ext not in {".pdf", ".docx"}:
            continue

        rel = path.relative_to(WATCH_DIR)
        key = rel.as_posix()
        current_hash = file_hash(path)

        if state.get(key) == current_hash:
            continue

        print(f"Processing {key}...")
        try:
            body = process_file(path)
        except Exception as e:
            print(f"  [Error] Failed to process {key}: {e}")
            continue

        if not body:
            continue

        modified = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        md_content = (
            f"# Local File: {path.name}\n\n"
            f"- **Relative Path:** `{key}`\n"
            f"- **File Type:** `{ext}`\n"
            f"- **Last Modified:** {modified}\n\n"
            f"---\n\n"
            f"{body}\n"
        )

        out_path = OUTPUT_DIR / f"{slugify(rel)}.md"
        out_path.write_text(md_content, encoding="utf-8")
        state[key] = current_hash
        updated += 1

    if updated:
        save_state(state)
    print(f"Sync complete: {updated} new/updated file(s) saved to {OUTPUT_DIR}")
    return updated


def watch_folder(interval: int = 5):
    print(f"Watching '{WATCH_DIR}' every {interval}s (Ctrl+C to stop)...")
    try:
        while True:
            sync_once()
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nStopped watching.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync local PDFs, docs, and screenshots to Markdown.")
    parser.add_argument("--watch", action="store_true", help="Continuously watch the folder for new/edited files")
    parser.add_argument("--interval", type=int, default=5, help="Polling interval in seconds for --watch")
    args = parser.parse_args()

    if args.watch:
        watch_folder(args.interval)
    else:
        sync_once()