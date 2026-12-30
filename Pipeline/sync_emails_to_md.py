import base64
import re
from html import unescape
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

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


SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

BASE_DIR = Path(__file__).resolve().parent.parent
CREDS_PATH = BASE_DIR / "credentials.json"
TOKEN_PATH = BASE_DIR / "token.json"
OUTPUT_DIR = BASE_DIR / "knowledge-base" / "emails"


def get_gmail_service(creds_path: Path, token_path: Path):
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not creds_path.exists():
                raise FileNotFoundError(
                    f"Missing OAuth client file at {creds_path}. Download it from Google Cloud Console."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
            creds = flow.run_local_server(port=0)

        token_path.write_text(creds.to_json(), encoding="utf-8")

    return build("gmail", "v1", credentials=creds)


def decode_b64url(data: str) -> str:
    # Gmail uses URL-safe base64 without padding
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def html_to_plain_text(html_str: str) -> str:
    cleaned = re.sub(r"(?is)<(style|script).*?>.*?</\1>", "", html_str)
    cleaned = re.sub(r"(?i)<br\s*/?>", "\n", cleaned)
    cleaned = re.sub(r"(?i)</(p|div|li|tr|h[1-6])>", "\n", cleaned)
    cleaned = re.sub(r"(?s)<[^>]+>", "", cleaned)
    cleaned = unescape(cleaned)
    lines = [line.strip() for line in cleaned.splitlines()]
    non_empty = [line for line in lines if line]
    return "\n\n".join(non_empty)


def extract_body_from_payload(payload: dict) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    def walk(part: dict) -> None:
        mime_type = part.get("mimeType", "")
        body_data = part.get("body", {}).get("data")

        if body_data:
            decoded = decode_b64url(body_data)
            if mime_type == "text/plain":
                plain_parts.append(decoded)
            elif mime_type == "text/html":
                html_parts.append(decoded)

        for child in part.get("parts", []):
            walk(child)

    walk(payload)

    if plain_parts:
        return "\n\n".join(p.strip() for p in plain_parts if p.strip())
    if html_parts:
        converted = [html_to_plain_text(h) for h in html_parts if h.strip()]
        return "\n\n".join(c for c in converted if c)
    return ""


def get_header(headers: list[dict], name: str) -> str:
    target = name.lower()
    for header in headers:
        if header.get("name", "").lower() == target:
            return header.get("value", "")
    return ""


def safe_filename(subject: str, msg_id: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", subject).strip("_")[:50]
    return f"{slug or 'email'}_{msg_id}.md"


def list_message_ids(
    service,
    query: str = "",
    max_total: int | None = 50,
    label_ids: list[str] | None = None,
) -> list[str]:
    message_ids: list[str] = []
    page_token: str | None = None

    while True:
        page_size = 100 if max_total is None else min(100, max_total - len(message_ids))
        if page_size <= 0:
            break

        kwargs = {
            "userId": "me",
            "maxResults": page_size,
            "pageToken": page_token,
        }
        if query:
            kwargs["q"] = query
        if label_ids:
            kwargs["labelIds"] = label_ids

        res = service.users().messages().list(**kwargs).execute()
        batch = res.get("messages", [])
        for item in batch:
            message_ids.append(item["id"])
            if max_total is not None and len(message_ids) >= max_total:
                return message_ids

        page_token = res.get("nextPageToken")
        if not page_token:
            break

    return message_ids


def sync_emails_to_markdown(
    max_total: int | None = 50,
    query: str = "",
    label_ids: list[str] | None = None,
) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    service = get_gmail_service(CREDS_PATH, TOKEN_PATH)

    try:
        msg_ids = list_message_ids(
            service=service,
            query=query,
            max_total=max_total,
            label_ids=label_ids,
        )
    except HttpError as err:
        raise RuntimeError(f"Failed to list Gmail messages: {err}") from err

    existing_ids = {
        p.stem.rsplit("_", 1)[-1]
        for p in OUTPUT_DIR.glob("*.md")
        if "_" in p.stem
    }

    written_count = 0
    skipped_count = 0

    for msg_id in msg_ids:
        if msg_id in existing_ids:
            skipped_count += 1
            continue

        try:
            msg = (
                service.users()
                .messages()
                .get(userId="me", id=msg_id, format="full")
                .execute()
            )
        except HttpError as err:
            print(f"Skipping message {msg_id} due to API error: {err}")
            continue

        payload = msg.get("payload", {})
        headers = payload.get("headers", [])

        subject = get_header(headers, "Subject") or "(No Subject)"
        sender = get_header(headers, "From") or "(Unknown Sender)"
        to = get_header(headers, "To")
        date = get_header(headers, "Date")
        thread_id = msg.get("threadId", "")
        body = scrub_secrets(extract_body_from_payload(payload))

        md_content = (
            f"# {subject}\n\n"
            f"- **From:** {sender}\n"
            f"- **To:** {to}\n"
            f"- **Date:** {date}\n"
            f"- **Gmail ID:** {msg_id}\n"
            f"- **Thread ID:** {thread_id}\n\n"
            f"---\n\n"
            f"{body}\n"
        )

        out_path = OUTPUT_DIR / safe_filename(subject, msg_id)
        out_path.write_text(md_content, encoding="utf-8")
        existing_ids.add(msg_id)
        written_count += 1

    print(
        f"Done. Written: {written_count}, Skipped (already synced): {skipped_count}, "
        f"Output dir: {OUTPUT_DIR}"
    )


if __name__ == "__main__":
    # Set max_total=None to fetch all matching messages across pages,
    # or pass a Gmail search query like query="newer_than:30d"
    sync_emails_to_markdown(max_total=50, query="")