# PRD: HDFC Mutual Fund FAQ Assistant

**Status:** Draft  
**Source:** `Doc/Problem Statement.txt`  
**Product type:** Working prototype (RAG demo)

## 1. Summary

Build a small FAQ assistant that answers factual questions about HDFC Mutual Fund schemes using only official public pages. Every answer includes one source link. The assistant does not give investment advice.

This is a retrieval-augmented generation (RAG) demo. Each pipeline stage persists its output so the data path can be inspected: load, chunk, embed, store, retrieve, generate.

## 2. Problem

Retail users and support or content teams repeatedly ask the same mutual-fund facts: expense ratio, exit load, minimum SIP, ELSS lock-in, riskometer, benchmark, and how to download statements. Answers must stay factual, short, and traceable to a public source. Opinion, portfolio advice, and return comparisons are out of scope.

## 3. Users

| User | Need |
|---|---|
| Retail user comparing schemes | Look up a single fact about an HDFC scheme and see where it came from |
| Support / content team | Answer repetitive mutual-fund questions with a consistent, cited reply |

## 4. Goals

- Answer factual scheme questions from a small, explicit corpus.
- Cite exactly one source URL in every answer, including refusals that point to an educational page.
- Refuse advice and portfolio questions with a polite, facts-only message.
- Show each RAG stage’s stored data so the demo can be walked through.
- Keep models, vector store, and source URLs configurable without code changes.

## 5. Non-goals

- Investment advice, buy/sell recommendations, or portfolio construction.
- Computing, ranking, or comparing returns or any performance claim.
- Scraping pages linked from the five seed pages.
- Screenshots or data from the Groww app back end.
- Third-party blogs as sources.
- Accepting or storing personal data.
- A production support tool, auth, or multi-AMC catalog.

## 6. Scope

### 6.1 Ingestion corpus

Scrape and store **only these five pages**. Do not follow links inside them.

| # | Page | URL |
|---|---|---|
| 1 | AMC overview — HDFC Mutual Fund | https://groww.in/mutual-funds/amc/hdfc-mutual-funds |
| 2 | Large Cap — HDFC Large Cap Fund Direct Growth | https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth |
| 3 | Flexi Cap — HDFC Flexi Cap Direct Plan Growth | https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth |
| 4 | ELSS (tax saver) — HDFC ELSS Tax Saver Fund Direct Plan Growth | https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth |
| 5 | Mid Cap — HDFC Mid Cap Fund Direct Growth | https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth |

Schemes in scope: HDFC Large Cap, HDFC Flexi Cap (page slug `hdfc-equity-fund-direct-growth`), HDFC ELSS Tax Saver, HDFC Mid Cap, plus the HDFC AMC overview.

### 6.2 Additional official URLs

The source-list deliverable asks for **15–25 URLs**. Those extra URLs are not scraped from links on the five pages. They are official public pages used only when the five scheme pages do not contain the fact, for example:

- How to download a capital-gains or account statement (Groww help or the AMC’s official statement page).
- Official factsheet, when the user asks about returns or performance.
- A relevant educational page (SEBI, AMFI, or the AMC) used when refusing advice.

Every extra URL must be public and official. No third-party blogs.

### 6.3 Question types the assistant answers

- Expense ratio
- Exit load
- Minimum SIP
- Lock-in (ELSS)
- Riskometer
- Benchmark
- How to download statements (including capital-gains statement)

### 6.4 Question types the assistant refuses

Opinionated or portfolio questions, including “Should I buy?” and “Should I sell?”.

Refusal behavior:

- Polite, facts-only message.
- No recommendation.
- One relevant educational link.
- Same length and “last updated” rules as a normal answer.

If the user asks for returns or a performance comparison, do not compute or compare. Link to the official factsheet.

## 7. User experience

Tiny UI:

- One welcome line.
- Three example questions the user can click or copy.
- A visible note: **Facts-only. No investment advice.**
- An answer area that shows the reply (at most three sentences) and one citation link.
- A line on every answer: `Last updated from sources: <date>`.

Example questions should cover a fact lookup, an ELSS lock-in question, and one question the assistant refuses or redirects (advice or returns).

No login. No form fields for PAN, Aadhaar, account numbers, OTP, email, or phone.

## 8. Answer contract

Every response must:

1. Identify the exact fact asked, or decide to refuse.
2. Stay within **three sentences**.
3. Include **one** clear citation URL.
4. End with `Last updated from sources: <date>` (the date the corpus was last loaded).
5. Avoid advice, predictions, and performance math.

If the corpus does not contain the fact, say so in one or two sentences and cite the closest official page (factsheet, AMC, SEBI, or AMFI). Do not invent a number.

## 9. Safety and compliance

| Rule | Requirement |
|---|---|
| Public sources only | Groww public pages, AMC pages, SEBI, AMFI, official factsheets. No app back-end captures. No blogs. |
| No PII | Do not accept or store PAN, Aadhaar, account numbers, OTPs, emails, or phone numbers. If a query contains these, do not persist them and do not echo them back. |
| No performance claims | Do not compute or compare returns. Point to the official factsheet. |
| No advice | Refuse buy/sell and portfolio questions. |
| Transparency | Answers ≤ 3 sentences, one link, last-updated line, facts-only disclaimer in the UI. |

## 10. System design

Pipeline stages run in order. Each stage writes its artifact to disk (or to the vector store, for embeddings) so the demo can show the data at that step.

```
config + .env
    → 1. Load (5 pages)
    → 2. Chunk
    → 3. Embed
    → 4. ChromaDB
    → 5. Retrieve (same embedder + same collection)
    → 6. Generate (LLM from .env)
    → answer + one citation
```

### 10.1 Phase 1 — Data loading

- Fetch the five URLs in config. Do not crawl outbound links.
- Store raw fetched content and fetch metadata (URL, title, fetch time, HTTP status) as explicit artifacts.
- Record the fetch date used later as `Last updated from sources`.

### 10.2 Phase 2 — Chunking

- Chunk with a strategy chosen for this corpus (scheme fact pages: short labeled fields such as expense ratio, exit load, SIP, lock-in, riskometer, benchmark).
- The coding agent selects the strategy (for example section- or field-aware splits rather than a blind fixed window) and documents the choice.
- Persist chunks with stable ids and metadata: source URL, scheme name, section label when present.

### 10.3 Phase 3 — Embedding

- Model: `sentence-transformers/all-MiniLM-L6-v2`.
- The model id lives in config so it can be changed.
- The same model is used at ingestion and at query time.
- Persist embeddings (via the vector store) with chunk text and metadata.

### 10.4 Phase 4 — Vector database

- Engine: **ChromaDB**.
- Collection name, persist directory, and embedding model are config values.
- Retrieval reads the same collection written at ingestion.

### 10.5 Retrieval and generation

- Embed the user query with the ingestion embedding model.
- Retrieve the top matching chunks from ChromaDB.
- Pass retrieved chunks plus the answer contract to the LLM.
- The model must ground the answer in retrieved text and return one URL from chunk metadata (or from the configured official-link list when refusing or redirecting).

**LLM**

- Provider for this exercise: **Groq** (API key from the environment, never committed).
- Model id is read from `.env` (problem statement names `qwen/qwen3.8-27b`; treat the env value as the source of truth so the id can be corrected without a code change).
- Config should allow swapping the chat provider. Named alternatives: Gemini, OpenAI, Anthropic, Mistral. The prototype ships with Groq wired up; other providers are selected through the same config and env keys, not hardcoded call sites.

### 10.6 What is configurable

| Setting | Where | Default |
|---|---|---|
| Seed page URLs | config | The five URLs in §6.1 |
| Embedding model | config | `sentence-transformers/all-MiniLM-L6-v2` |
| Vector DB engine and path | config | ChromaDB, local persist directory |
| Chat provider | config | Groq |
| Chat model id | `.env` | Value supplied for Groq |
| API keys | `.env` | Unset in repo |
| Official extra links (statement help, factsheets, education) | config or source list | Filled during build, 15–25 URLs total including the five seeds |

## 11. Functional requirements

1. Loading writes the five pages and does not fetch their internal links.
2. Chunks, embeddings, and the Chroma collection are stored and can be shown in the demo.
3. A query about expense ratio, exit load, minimum SIP, lock-in, riskometer, or benchmark returns the fact, one citation, and the last-updated line.
4. A query about downloading a capital-gains or account statement returns steps only if they appear in an official public source, plus one citation.
5. “Should I buy/sell?” and similar questions return a polite refusal, one educational link, and the last-updated line.
6. Return or comparison questions do not include calculated performance. They cite the official factsheet.
7. Answers are at most three sentences.
8. The UI shows the welcome line, three examples, and “Facts-only. No investment advice.”
9. PII in a query is not stored and not repeated in the answer.
10. Changing the embedding model, Chroma path, or chat model in config / `.env` does not require editing pipeline code.

## 12. Deliverables

| Deliverable | Acceptance |
|---|---|
| Working prototype | Hosted app or notebook. If hosting is not possible, a demo video of **3 minutes or less**. |
| Source list | CSV or Markdown of the **15–25** URLs used, including the five seed pages. |
| README | Setup steps, scope (HDFC AMC + the four schemes), and known limits. |
| Sample Q&A | **5–10** queries with the assistant’s answers and links. |
| Disclaimer | The facts-only, no-advice snippet used in the UI, also recorded in the README. |

## 13. Sample queries for the Q&A file

Cover at least:

1. Expense ratio of HDFC Large Cap Fund Direct Growth.
2. Exit load of HDFC Flexi Cap Direct Plan Growth.
3. Minimum SIP of HDFC Mid Cap Fund Direct Growth.
4. Lock-in period of HDFC ELSS Tax Saver Fund.
5. Riskometer and benchmark of one in-scope scheme.
6. How to download a capital-gains statement.
7. A refusal: “Should I buy HDFC Large Cap?”
8. A redirect: “Which of these funds has the best returns?”

## 14. Known limits (to state in the README)

- Corpus is HDFC AMC overview plus four direct-growth schemes. Other AMCs and plans are out of scope.
- Facts can change. The UI date is the last successful load, not a live quote.
- Statement-download steps depend on an official public page beyond the five scheme URLs.
- The assistant does not place orders, read portfolios, or see Groww account data.
- Retrieval can miss a fact if the page wording does not match the question; the assistant must say it does not have the fact instead of guessing.

## 15. Success criteria

- A reviewer can run the pipeline and inspect load, chunk, and Chroma artifacts.
- Each sample query in the Q&A file satisfies the answer contract.
- Advice and return-comparison queries are refused or redirected with one official link.
- No PII is persisted.
- README, source list, disclaimer, and prototype or demo video are all present.
