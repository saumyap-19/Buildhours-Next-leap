# Architecture: HDFC Mutual Fund FAQ Assistant

**Status:** Draft  
**Based on:** `Doc/PRD.md`  
**Product type:** Small RAG prototype (facts-only, cited answers)

## 1. Purpose

This document describes the technical architecture for the HDFC Mutual Fund FAQ Assistant. The system answers factual questions about a fixed HDFC corpus using retrieval-augmented generation (RAG). Every answer includes exactly one official source URL, a last-updated line, and no investment advice.

The architecture is optimized for inspectability: each pipeline stage produces a persisted artifact so a reviewer can walk the data path end to end.

## 2. Goals and constraints

### Goals

- Answer factual scheme questions from an explicit, official corpus.
- Make every answer traceable to one source URL.
- Persist load/chunk/embed/store artifacts for demo and debugging.
- Keep source URLs, embedding model, vector store path, and chat model configurable.
- Keep the UI tiny and the runtime simple (local prototype or hosted demo).

### Constraints (from PRD)

- **Corpus:** scrape/store only the 5 seed Groww pages listed in PRD §6.1. Do not crawl links from those pages.
- **Extra official URLs:** 15–25 total URLs in the source list; extra URLs are official public pages used for citations/redirects (statement help, factsheets, SEBI/AMFI/AMC education). They are not crawled from seed pages.
- **Answer contract:** ≤ 3 sentences, exactly 1 citation URL, ends with `Last updated from sources: <date>`.
- **Safety:** no investment advice, no return/performance calculations or comparisons, no PII acceptance/storage/echo.
- **Config:** embedding model, Chroma settings, seed URLs, and chat model/provider are config/env driven (no code edits to swap).

## 3. High-level architecture

```mermaid
flowchart LR
    subgraph Config
        C1[config/*.yaml|json]
        C2[.env]
    end

    subgraph Ingestion Pipeline
        L[1. Load] --> CH[2. Chunk]
        CH --> E[3. Embed]
        E --> V[(4. ChromaDB)]
    end

    subgraph Query Pipeline
        Q[User question] --> PII[PII/input guard]
        PII --> INT[Intent + scope check]
        INT -->|advice/returns/unsupported| REF[Refusal or redirect builder]
        INT -->|factual in-scope| R[5. Retrieve]
        R --> G[6. Generate]
        REF --> A[Answer + 1 citation + last-updated]
        G --> A
    end

    C1 --> L
    C1 --> R
    C1 --> V
    C2 --> G
    L --> AR[(artifacts/loaded/)]
    CH --> AC[(artifacts/chunks/)]
    V --> AD[(artifacts/chroma/)]
    R --> V
    A --> UI[Tiny web UI / notebook]
```

## 4. Components

### 4.1 Config loader

**Responsibility:** provide a single typed runtime config for ingestion and query paths.

- Reads non-secret settings from a committed config file (e.g. `config/settings.yaml`).
- Reads secrets/model selection from `.env` (e.g. `GROQ_API_KEY`, `CHAT_MODEL`).
- Validates required fields (5 seed URLs, embedding model, Chroma path/collection, chat provider/model).
- Exposes the configured `last_updated` source (ingestion manifest date) to the answer formatter.

**Key settings:**

| Setting | Source | Example/default |
|---|---|---|
| `seed_urls` | config | 5 URLs from PRD §6.1 |
| `official_links` | config/source list | 15–25 official URLs total (includes seeds) |
| `embedding_model` | config | `sentence-transformers/all-MiniLM-L6-v2` |
| `chroma.persist_dir` | config | `artifacts/chroma` |
| `chroma.collection_name` | config | `hdfc_faq` |
| `chat.provider` | config | `groq` |
| `chat.model` | `.env` | provider model id (env is source of truth) |
| `GROQ_API_KEY` etc. | `.env` | not committed |

### 4.2 Loader (Phase 1)

**Responsibility:** fetch the 5 seed pages and persist raw artifacts.

- Fetches only configured seed URLs; no link following/crawling.
- Captures per-page metadata: `url`, `title`, `fetched_at` (ISO timestamp), `http_status`, `content_type`, `extractor`.
- Stores raw HTML and extracted visible text (the text used downstream).
- Writes an ingestion manifest containing page list, fetch timestamps, and the corpus `last_updated_from_sources` date.
- Handles fetch failures explicitly (record status/error; do not silently drop a page).

**Artifacts:** `artifacts/loaded/manifest.json`, `artifacts/loaded/<slug>.html`, `artifacts/loaded/<slug>.txt`, `artifacts/loaded/<slug>.meta.json`.

### 4.3 Chunker (Phase 2)

**Responsibility:** split extracted page text into retrieval-friendly chunks with metadata.

- Uses a scheme-fact-aware strategy (not a blind fixed window). Recommended approach:
  - split by visible section/heading/label boundaries first (e.g. Expense Ratio, Exit Load, Minimum SIP, Lock-in, Riskometer, Benchmark, Fund Details);
  - keep label + value together;
  - apply a small max-character fallback split only when a section is too large, with overlap for context.
- Attaches metadata to every chunk: `chunk_id`, `source_url`, `scheme_name`, `page_title`, `section_label` (when detected), `chunk_index`, `text`.
- Produces stable chunk IDs (e.g. hash of `url + section + index + normalized_text`) so reruns are diffable.

**Artifacts:** `artifacts/chunks/chunks.jsonl` (or `.json`) containing chunk records.

### 4.4 Embedder (Phase 3)

**Responsibility:** convert chunk text to vectors using the configured model.

- Loads `sentence-transformers/all-MiniLM-L6-v2` by default (configurable).
- Uses the same embedder instance/model id for ingestion and query embedding.
- Batches embeddings for ingestion; embeds one query string at query time.
- Exposes `embed_texts(texts: list[str]) -> list[vector]`.

**Artifact:** embeddings are persisted in Chroma; optional debug export `artifacts/embeddings/embeddings.meta.json` (model, dimension, count, created_at).

### 4.5 Vector store (Phase 4)

**Responsibility:** store and retrieve chunk vectors + metadata.

- Engine: ChromaDB with local persistent storage.
- Collection name and persist directory come from config.
- Upsert records with: `id`, `embedding`, `document` (chunk text), `metadata` (source_url, scheme_name, section_label, page_title, chunk_index).
- Retrieval API: `query(embedding, top_k, where?) -> matches` returning text + metadata + distance.

**Artifact:** `artifacts/chroma/` (Chroma persistent directory).

### 4.6 Retriever (Phase 5)

**Responsibility:** find the most relevant chunks for a user question.

- Embeds the query with the same configured embedding model.
- Queries Chroma for top-k chunks (small k, e.g. 3–5; configurable).
- Optionally applies lightweight metadata filtering when scheme intent is obvious (e.g. "HDFC Mid Cap" -> scheme_name filter) but must not exclude all results incorrectly.
- Returns retrieved chunks, scores/distances, and source metadata to the generator.
- Does not invent citations; it only returns evidence.

### 4.7 Answer generator / policy layer (Phase 6)

**Responsibility:** produce a compliant final answer.

This is the policy boundary. It combines rule-based checks with LLM grounding.

**Input:** user question, retrieved chunks, config (official links, last_updated date), answer contract.

**Processing:**

1. **PII guard:** detect obvious PII patterns (PAN/Aadhaar/account number/OTP/email/phone). Do not log/store/echo the raw value; redact internally and return a safe response asking the user to remove personal data.
2. **Intent classification (rule-first):**
   - *Advice/portfolio* ("should I buy/sell", "which is best for me", allocation) -> refusal template.
   - *Performance/returns comparison* ("best returns", "1Y/3Y return", "which performed better") -> redirect to official factsheet; no calculations.
   - *Factual in-scope* (expense ratio, exit load, minimum SIP, lock-in, riskometer, benchmark, statement download) -> RAG answer.
   - *Out of scope / unknown* -> "don't have that fact" + closest official link.
3. **Context assembly:** pass top chunks (text + source_url + scheme/section metadata) to the LLM.
4. **LLM call:** provider abstraction (`ChatProvider.generate(messages, model, ...)`) with Groq as default implementation. Model id from `.env`.
5. **Post-validation:**
   - enforce ≤ 3 sentences;
   - enforce exactly 1 citation URL (from retrieved chunk metadata or configured official-link list);
   - ensure `Last updated from sources: <date>` is present;
   - reject/repair advicey language or computed performance numbers;
   - if evidence is missing, return a safe "not found in corpus" response.

**Output:** structured answer object:

```json
{
  "answer": "...",
  "citation_url": "https://...",
  "last_updated_from_sources": "YYYY-MM-DD",
  "type": "factual|refusal|redirect|not_found|pii_warning",
  "sources_used": ["chunk_id"]
}
```

### 4.8 UI

**Responsibility:** tiny interface for demo.

- Shows welcome line.
- Shows 3 example questions (click/copy).
- Shows permanent disclaimer: **Facts-only. No investment advice.**
- Submits question to backend/notebook function.
- Renders answer text, citation as a clickable link, and last-updated line.
- No auth, no account fields, no PII forms.

Implementation options (either is acceptable per PRD): a small web app (e.g. Streamlit/FastAPI+minimal HTML) or a notebook with the same visible elements.

## 5. Data model

### 5.1 Loaded page manifest (`artifacts/loaded/manifest.json`)

```json
{
  "corpus_name": "hdfc_groww_v1",
  "last_updated_from_sources": "2026-...",
  "pages": [
    {
      "url": "https://...",
      "slug": "hdfc-large-cap-fund-direct-growth",
      "title": "...",
      "fetched_at": "2026-...",
      "http_status": 200,
      "html_path": "artifacts/loaded/....html",
      "text_path": "artifacts/loaded/....txt",
      "meta_path": "artifacts/loaded/....meta.json"
    }
  ]
}
```

### 5.2 Chunk record (`artifacts/chunks/chunks.jsonl`)

```json
{
  "chunk_id": "sha1:...",
  "source_url": "https://groww.in/mutual-funds/...",
  "scheme_name": "HDFC Large Cap Fund Direct Growth",
  "page_title": "...",
  "section_label": "Expense Ratio",
  "chunk_index": 3,
  "text": "Expense ratio: ...",
  "fetched_at": "2026-..."
}
```

### 5.3 Chroma record

- `id`: `chunk_id`
- `document`: chunk text
- `embedding`: float vector from configured model
- `metadata`: `source_url`, `scheme_name`, `page_title`, `section_label`, `chunk_index`, `fetched_at`

### 5.4 Source list deliverable (`sources.csv` or `sources.md`)

Contains 15–25 official URLs used by the project, including the 5 seed pages. Columns/fields: `url`, `type` (seed/factsheet/statement-help/education/amc), `used_for`, `notes`.

## 6. Request flows

### 6.1 Ingestion flow (offline / build-time)

```mermaid
sequenceDiagram
    participant C as Config
    participant L as Loader
    participant CH as Chunker
    participant E as Embedder
    participant V as ChromaDB
    participant FS as artifacts/

    C->>L: seed URLs
    L->>L: fetch 5 pages only
    L->>FS: html/txt/meta/manifest
    L->>CH: extracted page records
    CH->>CH: section-aware split + metadata
    CH->>FS: chunks.jsonl
    CH->>E: chunk texts
    E->>V: upsert(ids, embeddings, docs, metadata)
    V->>FS: persist chroma directory
```

### 6.2 Query flow (runtime)

```mermaid
sequenceDiagram
    participant U as User
    participant UI as UI
    participant P as Policy/Generator
    participant R as Retriever
    participant V as ChromaDB
    participant LLM as Chat Provider (Groq)

    U->>UI: question
    UI->>P: question
    P->>P: PII guard + intent check
    alt advice / returns / PII / unsupported
        P->>P: select official link + template
        P-->>UI: compliant refusal/redirect
    else factual in-scope
        P->>R: retrieve(question)
        R->>V: embed query + similarity search
        V-->>R: top chunks + metadata
        R-->>P: evidence
        P->>LLM: grounded prompt + chunks + contract
        LLM-->>P: draft answer
        P->>P: validate (<=3 sentences, 1 URL, no advice, last-updated)
        P-->>UI: final answer
    end
```

## 7. Prompting and citation strategy

- System instruction states: facts-only, use only provided context, no advice, no performance math, max 3 sentences, exactly one citation URL, include last-updated line.
- Context includes chunk text plus `source_url`, `scheme_name`, and `section_label` for each retrieved chunk.
- The model is instructed to choose the single best supporting URL from provided context.
- For refusals/redirects, the URL comes from the configured official-links list (education page or factsheet), not from model guesswork.
- Post-validation is authoritative: if the model output violates the contract, the application repairs or replaces it with a deterministic safe response.

## 8. Safety and compliance controls

| Risk | Control |
|---|---|
| Investment advice | Intent guard refuses buy/sell/portfolio questions; prompt + post-check disallow recommendation language |
| Performance claims | Returns/comparison intent redirects to official factsheet; no calculation code path |
| PII leakage | Regex/pattern guard for PAN/Aadhaar/account/OTP/email/phone; do not persist raw query when PII detected; do not echo value |
| Hallucinated facts | Answer must be grounded in retrieved chunks; missing evidence => "not found in corpus" response |
| Hallucinated citation | Citation URL must be in retrieved metadata or configured official-link allowlist |
| Source drift/crawl creep | Loader uses explicit URL allowlist of 5 seeds; no link follower |
| Secret leakage | `.env` in `.gitignore`; keys read from environment only |
| Stale facts | Every response includes `Last updated from sources: <date>` from ingestion manifest |

## 9. Suggested project layout

```text
.
├── architecture.md
├── README.md
├── requirements.txt
├── .env.example
├── .gitignore
├── config/
│   └── settings.yaml            # seed URLs, official links, models, chroma settings
├── data/
│   └── source_list.csv          # 15-25 official URLs deliverable
├── artifacts/                   # generated; inspectable demo outputs
│   ├── loaded/
│   ├── chunks/
│   └── chroma/
├── src/
│   ├── config.py                # config + env loading
│   ├── load.py                  # phase 1
│   ├── chunk.py                 # phase 2
│   ├── embed.py                 # phase 3
│   ├── store.py                 # Chroma upsert/query
│   ├── retrieve.py              # phase 5
│   ├── generate.py              # phase 6 + policy/validation
│   ├── providers/
│   │   ├── base.py
│   │   └── groq_provider.py     # default; others pluggable
│   └── app.py                   # tiny UI / API entrypoint
├── scripts/
│   └── ingest.py                # runs load->chunk->embed->store
├── notebooks/                   # optional demo notebook
├── sample_qna.md                # 5-10 sample queries/answers
└── Doc/
    └── PRD.md
```

This is a suggested layout; the implementation may be a single notebook if it still persists/exports the same artifacts.

## 10. Configuration and secrets

Example `.env.example`:

```env
CHAT_PROVIDER=groq
CHAT_MODEL=qwen/qwen3.8-27b
GROQ_API_KEY=
```

Example config shape:

```yaml
seed_urls:
  - https://groww.in/mutual-funds/amc/hdfc-mutual-funds
  - https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth
  - https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth
  - https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth
  - https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth

embedding:
  model: sentence-transformers/all-MiniLM-L6-v2

chroma:
  persist_dir: artifacts/chroma
  collection_name: hdfc_faq

retrieval:
  top_k: 4

official_links:
  # 15-25 official URLs total; include factsheet/statement-help/education links
  - url: https://...
    type: education
    used_for: advice refusal
```

## 11. Deployment / demo options

- **Local web app (preferred for prototype):** run ingestion script, then start a small UI server; user asks questions in browser.
- **Notebook:** run cells in order (load -> chunk -> embed -> store -> query) and show artifacts inline.
- **Hosted demo:** same app deployed to a simple host; secrets supplied via environment variables.
- **Fallback deliverable:** ≤3 minute demo video showing pipeline artifacts and sample Q&A.

## 12. Observability and evaluation

For a small demo, lightweight observability is sufficient:

- Log stage counts: pages loaded, chunks created, vectors stored, top-k retrieved.
- Persist ingestion manifest and chunk file for inspection.
- Keep sample Q&A (`sample_qna.md`) with question, answer, citation, and pass/fail against contract.
- Manual checks:
  - factual questions return correct citation from corpus;
  - advice/returns questions refuse/redirect;
  - every answer has 1 link and last-updated line;
  - PII input is not echoed or stored.

## 13. Tradeoffs and limits

- **Small fixed corpus:** simple and auditable, but limited coverage (only 4 schemes + AMC overview).
- **Rule-first policy layer:** more predictable compliance than LLM-only classification.
- **Local Chroma persistence:** easy demo artifact; not a multi-user production store.
- **No live refresh:** `last_updated_from_sources` reflects ingestion time; facts may change on source pages.
- **Retrieval miss risk:** if wording differs, system should respond with "not found in corpus" rather than guessing.
- **Statement-download coverage:** depends on official public pages added to the source list beyond the 5 scheme pages.
