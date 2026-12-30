# Personal RAG Pipeline

A retrieval-augmented generation (RAG) pipeline over your own data: Gmail, local files
(PDF/DOCX/images/text), GitHub repos and shell history. Everything is converted to Markdown,
chunked by an LLM, embedded into ChromaDB, and queried with query rewriting + LLM reranking.

## Layout

| File | Purpose |
|------|---------|
| `Pipeline/sync_emails_to_md.py` | Gmail API → `knowledge-base/emails/*.md` |
| `Pipeline/sync_files_to_md.py` | PDFs, DOCX, images (vision OCR), text in `dropzone/` → `knowledge-base/files/` (`--watch` supported) |
| `Pipeline/sync_github_to_md.py` | Repo READMEs, commits, issues/PRs → `knowledge-base/github/` |
| `Pipeline/sync_shell_to_md.py` | Cleaned shell history → `knowledge-base/shell/` |
| `Pipeline/ingest.py` | LLM chunking + embeddings into ChromaDB (`preprocessed_db/`) |
| `Pipeline/answer.py` | `answer_question(question, history)`: rewrite → retrieve → rerank → answer |

All sync scripts redact common secrets (API keys, tokens, passwords) before writing.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install openai litellm chromadb pydantic tenacity tqdm python-dotenv requests pymupdf python-docx \
    google-api-python-client google-auth-oauthlib
cp .env.example .env   # then fill in your keys
```

For Gmail, put an OAuth client file named `credentials.json` in the project root
(Google Cloud Console → Gmail API, read-only scope). The first run opens a browser and creates `token.json`.

## Usage

```bash
python Pipeline/sync_emails_to_md.py
python Pipeline/sync_files_to_md.py [--watch]
python Pipeline/sync_github_to_md.py
python Pipeline/sync_shell_to_md.py
python Pipeline/ingest.py          # build the vector DB
```

```python
from Pipeline.answer import answer_question
answer, chunks = answer_question("What DevOps jobs did I get emails about?")
```

## Privacy

`.env`, `credentials.json`, `token.json`, `knowledge-base/`, `dropzone/` and the vector DB are
git-ignored: they contain personal data and must never be committed.
