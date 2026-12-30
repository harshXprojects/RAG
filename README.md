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
| `app.py` | Gradio chat UI (answer + the retrieved context side by side) |
| `evaluator.py` | Gradio dashboard: retrieval (MRR, nDCG, keyword coverage) and LLM-judged answer quality |
| `evaluation/` | `eval.py` (metrics + judge), `test.py` (test model), `tests.jsonl` (your test questions) |

All sync scripts redact common secrets (API keys, tokens, passwords) before writing.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt   # needs Gradio 6+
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

Then chat with your data and evaluate it (run from the project root):

```bash
python app.py                      # chat UI
python evaluator.py                # evaluation dashboard
python -m evaluation.eval 0        # evaluate a single test from the CLI
```

Or from Python:

```python
from Pipeline.answer import answer_question
answer, chunks = answer_question("What DevOps jobs did I get emails about?")
```

## Evaluation

Each line of `evaluation/tests.jsonl` is a test:

```json
{"question": "...", "keywords": ["must", "appear"], "reference_answer": "...", "category": "jobs"}
```

- **Retrieval:** MRR and nDCG over the keywords found in the top-10 retrieved chunks, plus keyword coverage (%).
- **Answer:** an LLM judge scores accuracy, completeness and relevance (1-5) against `reference_answer`.

The bundled tests target the sample email data. Replace them with questions about your own knowledge base,
and re-run `Pipeline/ingest.py` whenever the knowledge base changes.

## Privacy

`.env`, `credentials.json`, `token.json`, `knowledge-base/`, `dropzone/` and the vector DB are
git-ignored: they contain personal data and must never be committed.
