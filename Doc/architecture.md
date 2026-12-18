# Architecture: HDFC Mutual Fund FAQ Assistant

**Status:** Draft  
**Source:** `Doc/PRD.md`  
**Kind:** RAG prototype. Each stage writes an artifact a reviewer can open.

## 1. What the system is

A small local app that answers factual questions about four HDFC direct-growth schemes and the HDFC AMC overview. Answers come from a fixed public corpus, include one source URL, and stay within three sentences. The assistant refuses investment advice and does not compute returns.

Two paths share one process:

- **Ingestion** runs offline: load → chunk → embed → ChromaDB.
- **Query** runs when the user asks: guard → retrieve from the same collection → generate with the configured LLM → attach one citation and the load date.

There is no login, no account integration, and no crawl beyond the five seed URLs.

## 2. Context

```mermaid
flowchart LR
  user[Retail user or support] --> ui[Tiny UI]
  ui --> app[Query service]
  app --> chroma[(ChromaDB)]
  app --> llm[Chat model via Groq]
  ingest[Ingestion job] --> pages[Five Groww public pages]
  ingest --> chroma
  config[config file] --> ingest
  config --> app
  env[.env keys and model id] --> app
  links[Official extra URLs] --> app
```

| Actor or system | Role |
|---|---|
| User | Asks one question in the UI. Sees the disclaimer and one cited answer. |
| Tiny UI | Welcome line, three example questions, facts-only note, answer plus citation. |
| Ingestion job | Fetches the five pages and fills ChromaDB. |
| Query service | Classifies the question, retrieves or refuses, calls the LLM, enforces the answer contract. |
| ChromaDB | Persists chunk text, metadata, and embeddings. |
| Groq | Default chat provider. Model id comes from `.env`. |
| Config | Seed URLs, embedding model, Chroma path, chat provider, official extra links. |
| `.env` | API keys and chat model id. Never committed. |

Official extra URLs (statement help, factsheets, SEBI/AMFI education) are listed in config. They are not discovered by following links on the five seed pages.

## 3. Runtime view

One Python process is enough for the prototype.

| Piece | Responsibility |
|---|---|
| UI | Renders the disclaimer and sends the raw question to the query service. It does not call the LLM or Chroma itself. |
| Query service | Owns guardrails, retrieval, prompting, and the final answer shape. |
| Ingestion job | A separate command the operator runs before the demo, and again when sources should be refreshed. |
| Artifact store | Files on disk plus the Chroma persist directory. |

Suggested layout:

```
config.yaml          # non-secret settings
.env                 # GROQ_API_KEY, CHAT_MODEL, optional other provider keys
data/raw/            # one file per seed page + manifest.json
data/chunks/         # chunks.jsonl
data/chroma/         # Chroma persist directory
src/ingest/          # load, chunk, embed
src/query/           # guard, retrieve, generate, answer contract
src/ui/              # tiny UI
```

## 4. Ingestion pipeline

Stages run in order. A later stage reads the previous stage’s artifact. Re-running ingestion replaces that stage’s output so the demo always matches the latest load.

```mermaid
flowchart TD
  cfg[config.yaml seed URLs] --> load[1 Load]
  load --> raw[data/raw pages + manifest.json]
  raw --> chunk[2 Chunk]
  chunk --> chunks[data/chunks/chunks.jsonl]
  chunks --> embed[3 Embed]
  embed --> chroma[4 ChromaDB data/chroma]
```

### 4.1 Load

- HTTP GET each of the five URLs in config. Do not parse or fetch `href`s.
- Save the fetched body and a manifest record: url, title, scheme name, HTTP status, fetch timestamp.
- The manifest’s fetch date is the only value later printed as `Last updated from sources`.
- A non-200 response is stored with its status and excluded from chunking. The job fails the demo run if any seed page is missing, so the corpus is not silently partial.

### 4.2 Chunk

Groww scheme pages are short labeled facts (expense ratio, exit load, minimum SIP, lock-in, riskometer, benchmark) plus a smaller amount of prose. Questions ask for one of those labels. A fixed token window would mix neighboring facts and make the citation point at a blob instead of a field.

**Strategy: field-and-section chunks.**

1. Extract visible text from the saved page. Drop scripts, nav, and footer chrome.
2. When a known label is present, emit **one chunk per field**. Chunk text is the label plus its value, nothing else.
3. Remaining prose is split on headings into **section chunks**. If a section is still long, split it on paragraph boundaries with a modest overlap. Do not use a blind fixed-size window as the primary split.
4. The AMC overview page is section-chunked the same way. It has no scheme fact row.

Known labels: expense ratio, exit load, minimum SIP, lock-in, riskometer, benchmark.

Each chunk record:

| Field | Purpose |
|---|---|
| `id` | Stable id: slug + section or field name |
| `text` | The only string that is embedded |
| `url` | Citation URL. Always the seed page this chunk came from |
| `scheme` | Scheme name, or `HDFC Mutual Fund` for the AMC page |
| `section` | Field label or heading |
| `page_type` | `scheme` or `amc` |

Chunks are written to `data/chunks/chunks.jsonl` before embedding, so the demo can show the chunk stage without opening Chroma.

### 4.3 Embed

- Model: `sentence-transformers/all-MiniLM-L6-v2`, read from config.
- Encode `text` only. Metadata is stored beside the vector and is not part of the embedding input.
- The query path loads this same model id from config. Ingestion and query must not drift.

### 4.4 ChromaDB

- Engine, persist directory, and collection name come from config.
- Default: local persistent Chroma at `data/chroma`, one collection for this corpus.
- Upsert by chunk `id` so a re-run replaces vectors instead of duplicating them.
- Stored payload per row: embedding, `text`, and the metadata columns above.
- Query reads this collection only. It does not create a second index.

## 5. Query path

```mermaid
flowchart TD
  q[User question] --> pii[PII screen]
  pii -->|identifiers present| drop[Do not store. Answer without echoing them]
  pii --> intent[Intent]
  intent -->|advice| refuse[Polite refusal + educational URL]
  intent -->|returns or compare| sheet[No math. Cite official factsheet URL]
  intent -->|fact or statement how-to| retrieve[Embed query + Chroma search]
  retrieve --> grounded{Supporting chunk?}
  grounded -->|yes| gen[LLM with chunks + contract]
  grounded -->|no| miss[Say the fact is not in the corpus + closest official URL]
  gen --> contract[Enforce 3 sentences, one URL, last-updated line]
  refuse --> contract
  sheet --> contract
  miss --> contract
  drop --> contract
```

### 5.1 PII screen

Before retrieval or logging, detect PAN, Aadhaar, account numbers, OTPs, emails, and phone numbers. Do not write the raw question to disk or to the vector store. Do not repeat the identifier in the answer. The reply still follows the answer contract and points at a general official page, not at an account.

### 5.2 Intent

A small classifier, implemented as prompt instructions on the chat model or as keyword rules in front of it, picks one route:

| Intent | Examples | Retrieval | Citation |
|---|---|---|---|
| Fact | Expense ratio, exit load, minimum SIP, lock-in, riskometer, benchmark | Yes, top chunks from Chroma | URL on the chosen chunk |
| Statement how-to | How to download a capital-gains statement | Yes, plus the configured statement-help URL if the five pages do not contain the steps | That official help URL |
| Advice | Should I buy, sell, or switch | No | Configured SEBI, AMFI, or AMC educational URL |
| Performance | Returns, which fund is better, ranking | No | Configured official factsheet URL for the named scheme, or the AMC page if no scheme is named |
| Missing fact | In-scope question with no supporting chunk | Retrieval ran and failed | Closest official page. The answer says the fact is not in the corpus |

Advice and performance routes must not ask the model to invent a number or a recommendation. The citation for those routes comes from config, not from a guessed URL.

### 5.3 Retrieve

- Embed the question with `all-MiniLM-L6-v2`.
- Query the ingestion collection. Return a small top-k (config, default 4) with text and metadata.
- Pass only those chunks into the prompt. The model may cite a URL that appears on a retrieved chunk, or a config URL on the refuse and redirect routes.

### 5.4 Generate

- Provider defaults to Groq. The API key and model id (`CHAT_MODEL` in `.env`) are read at startup.
- The problem statement names `qwen/qwen3.8-27b`. The running id is whatever `.env` sets, so a corrected Groq model name does not require a code change.
- Other providers (Gemini, OpenAI, Anthropic, Mistral) are selected by the chat-provider field in config and their own env keys. Call sites go through one chat interface. The prototype ships with the Groq implementation.
- The prompt carries the answer contract: answer the exact fact or refuse, at most three sentences, one URL, no advice, no return math, use only the supplied chunks.
- After the model returns, the service checks the contract. If the draft has more than one URL, extra sentences, or a number that is not in the chunks, the service regenerates once or falls back to the missing-fact template. The UI never shows an uncited answer.

The last-updated line is appended by the service from `data/raw/manifest.json`, not written by the model, so it cannot drift from the load.

## 6. UI

The UI is a thin client over the query service.

- Welcome line.
- Three example questions: one fact lookup, one ELSS lock-in question, one advice or returns question.
- Standing note: **Facts-only. No investment advice.**
- Answer region: reply text, one link, `Last updated from sources: <date>`.
- No inputs for PAN, Aadhaar, account number, OTP, email, or phone.

## 7. Configuration

| Setting | Where | Default |
|---|---|---|
| Seed page URLs | `config.yaml` | The five Groww URLs in the PRD |
| Embedding model | `config.yaml` | `sentence-transformers/all-MiniLM-L6-v2` |
| Chroma path and collection | `config.yaml` | `data/chroma`, one collection |
| Top-k | `config.yaml` | 4 |
| Chat provider | `config.yaml` | `groq` |
| Chat model id | `.env` `CHAT_MODEL` | Set locally for Groq |
| API keys | `.env` | Unset in the repo |
| Statement-help, factsheet, and education URLs | `config.yaml` | Filled during build so the full source list is 15–25 URLs |

Changing the embedding model, Chroma path, or chat model is a config or env edit. Pipeline code stays the same. After an embedding-model change, ingestion must be re-run so query vectors match the collection.

## 8. Data the demo can show

| Stage | Artifact | What a reviewer sees |
|---|---|---|
| Load | `data/raw/` and `manifest.json` | The five pages and the fetch date |
| Chunk | `data/chunks/chunks.jsonl` | One record per field or section, with URL and scheme |
| Embed + store | `data/chroma/` | Collection count and a sample record’s text and metadata |
| Retrieve | Query trace, optional | Top chunks and scores for a sample question |
| Generate | Sample Q&A file | 5–10 answers, each with one link |

Embeddings live in Chroma rather than in a separate vector file. The chunk file is the human-readable stage between text and the database.

## 9. Boundaries

- Corpus is the HDFC AMC overview and four direct-growth scheme pages. Other AMCs and plans are out of scope.
- The loader never follows links on those pages.
- Sources are public official pages only: Groww, the AMC, SEBI, AMFI, official factsheets. No blogs and no app back-end data.
- The assistant does not place orders, read a portfolio, or compare performance.
- Facts can change. The date on the answer is the last successful load.
- If retrieval does not support a number, the answer says so. It does not guess.

## 10. Failure behavior

| Condition | Behavior |
|---|---|
| Seed page fetch fails | Ingestion stops. Query keeps serving the previous good collection, and the UI date stays on that load. |
| Chroma is empty | Query tells the user the corpus is not loaded. It does not call the LLM for a fact. |
| LLM or Groq error | UI shows a short failure line and no fabricated fact. |
| Question contains PII | Identifier is dropped before any log or prompt persistence, and is not echoed. |
| Advice or returns question | Template route with one config URL. No retrieval numbers in the answer. |
