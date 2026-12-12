# Provena

> Claim verification that counts **independent origins**, not links.

---

## 1. The problem

Search-based fact checkers, human and AI, tend to treat "many sources agree" as evidence. But ten articles can all be copies of one press release, and a company's own announcement can be repeated by a dozen tech sites without anyone independently checking it. Repetition looks like confirmation.

## 2. What Provena does

Paste one factual claim. Provena searches the web, fetches the full pages, groups copied and near-copied articles into **origin clusters**, works out whether each cluster supports or refutes the claim, and returns a verdict based on how many *independent* origins there are.

It also shows the earliest source it could find in each cluster, and a live evidence graph in which echoes visibly collapse into one node.

### Prior art

Source-independence checking is not a new idea. For example, `corroborate-mcp` already checks how independently a claim is reported, but it does not do stance detection (supports vs. refutes). Provena combines independence and stance, visualises both, and measures every stage against labelled data.

---

## 3. Scope

| | |
|---|---|
| **Input** | One factual claim in English, as text |
| **Output** | Verdict, origin clusters with stance and quoted passages, earliest source found per cluster |
| **Out of scope** | Opinions, predictions, images, video, other languages, user accounts, multi-claim paragraphs |

### Verdicts

| Verdict | Meaning |
|---|---|
| `SUPPORTED` | Independent origins (or one authoritative origin) support the claim |
| `REFUTED` | Independent origins (or one authoritative origin) contradict the claim |
| `DISPUTED` | Independent origins disagree with each other |
| `INSUFFICIENT` | Not enough independent evidence, or the evidence is self-reported |

A claim that is too vague or unverifiable (for example "fastest in India" with no test or measure) is flagged during triage and receives **no verdict**.

### Verdict rules

1. **Count independent origins, never raw links.** Twelve copies of one article are one piece of evidence.
2. **Single-origin rule.** One origin gives `SUPPORTED` or `REFUTED` only if it is the *direct authority on that exact claim*, such as an organisation stating what it itself announced. The result always carries a visible **"single origin"** label. Otherwise the verdict is `INSUFFICIENT`.
3. **Self-reported claims are not independent confirmation.** A company's own benchmark, repeated by many sites, is still one self-reported origin.
4. **Vague or unverifiable claims get no verdict.** They are flagged instead.

Worked examples:

| Claim | Evidence | Verdict |
|---|---|---|
| "The government announced policy X" | The government's own notice | `SUPPORTED` (single origin) |
| "Policy X cut unemployment by 20%" | The same government's notice | `INSUFFICIENT` (grading its own work) |
| "The government announced policy X" | One anonymous post | `INSUFFICIENT` |
| "Our app is the fastest in India" | Press release plus 12 sites repeating it | `INSUFFICIENT`, and flagged as vague |

`INSUFFICIENT` is **not** `REFUTED`: the claim has not been shown false, only that the evidence is not independent.

---

## 4. Architecture

A run takes a minute or more, so the HTTP request cannot wait for it. The API accepts the claim, saves a job and replies immediately. A worker does the slow work and writes one **event** per step to the database. The browser streams those events.

```
Browser --POST claim--> API --saves job--> Postgres
   ^                                          |
   |                                     worker picks up job
   +---- live stream (reads events) <--- writes an event per step
```

### Worker pipeline

1. **Triage** (LLM): is the claim checkable? Restate it precisely.
2. **Search** (Tavily): find candidate pages.
3. **Fetch and extract**: download and clean the full text of each page.
4. **Cluster** (MinHash, no LLM): group copies and near-copies into origin clusters.
5. **Stance** (LLM): for each cluster, supports / refutes / not relevant, with the proving passage.
6. **Verdict** (plain code): apply verdict rules 1 to 4.
7. **Save** the result.

### Design principles

- **The LLM never decides the verdict.** It reads text and reports stances; ordinary, testable code applies the rules. Each verdict is stored together with the rule that produced it.
- **The worker does not care who is watching.** A dropped connection never affects the run.
- **Events are the source of truth for the UI.** Live view, reconnect, replay and recorded demos all read the same events.
- **No heavyweight local ML.** Embeddings and the LLM are hosted APIs, so the server stays small enough for free hosting.
- **No agent framework.** The pipeline is mostly linear, so plain async code is simpler to reason about and test.

### Resumable streaming

Every event has a per-job counter `seq` (1, 2, 3, ...). The browser remembers the last `seq` it received. On reconnect it asks for "everything after N" (browsers send this automatically as the `Last-Event-ID` header for Server-Sent Events). If the job already finished, the missed events include the final `complete` event; if it is still running, the server sends the backlog and then keeps streaming. It is the same request in both cases.

**Why `seq` and not a timestamp:** timestamps can tie (two events in the same instant) and clocks can skew, so a timestamp cannot be an exact bookmark. `seq` is unique per job and only increases. `created_at` is kept for display and debugging, never for ordering.

---

## 5. Data model

| Table | Holds | Key columns |
|---|---|---|
| `jobs` | One run | `id`, `claim_text`, `status`, `verdict`, `verdict_rule`, `created_at` |
| `events` | Step log | `job_id`, `seq`, `type`, `payload`, `created_at` |
| `pages` | Fetched web pages (stored once) | `id`, `url`, `domain`, `text`, `content_hash`, `fetched_at` |
| `job_pages` | Which pages a job used | `job_id`, `page_id`, `search_rank` |
| `clusters` | Origin groups | `id`, `job_id`, `earliest_page_id`, `stance`, `passage` |
| `cluster_pages` | Cluster members | `cluster_id`, `page_id`, `similarity` |

Constraints and notes:

- `UNIQUE (job_id, seq)` on `events`. The database itself prevents duplicate bookmarks.
- Pages are stored once and linked to jobs, so a repeated article is not fetched twice.
- One worker handles one job at a time, which avoids two writers racing for the same `seq`. The unique constraint is the safety net.
- Postgres with pgvector handles both relational data and vector search, so no separate vector store is needed.

---

## 6. API

| Method | Path | Does |
|---|---|---|
| `POST` | `/jobs` | Accept a claim, return `job_id` immediately |
| `GET` | `/jobs/{id}` | Current state and final result |
| `GET` | `/jobs/{id}/events` | Event stream; resumes from `Last-Event-ID` |
| `GET` | `/health` | Health check |

### Event types

`triage_done`, `search_done`, `page_fetched`, `clusters_formed`, `stance_done`, `verdict`, `complete`, `error`

---

## 7. Tech stack

| Layer | Choice | Why |
|---|---|---|
| Frontend | React, TypeScript, Vite | Fast iteration, strong typing |
| Graph and motion | React Flow, d3-force, Motion | Echoes visibly collapsing |
| API | FastAPI, Pydantic v2 | Typed, async, auto docs |
| Pipeline | Plain async Python | Explainable, testable, no framework overhead |
| Data | Postgres + pgvector | One database for everything |
| Job queue | A Postgres table | Locking and retries without extra services |
| Search / extraction | Tavily, trafilatura | Full page text, not just snippets |
| Copy detection | MinHash (datasketch) | The core engineering piece |
| Models | Hosted LLM and embeddings | No PyTorch on the server |
| Quality | pytest, ruff, Playwright, GitHub Actions | Automated verification |
| Hosting | Vercel (web), Render (API), Neon (DB) | Free tiers |

---

## 8. Repository layout

```
provena-trace/
├── apps/
│   ├── api/          # FastAPI + worker (Python)
│   └── web/          # React app
├── eval/             # labelled datasets + benchmark scripts
├── docs/
│   └── decisions/    # one short note per major design decision
├── PROJECT.md
├── README.md
├── LICENSE           # MIT
└── .gitignore
```

---

## 9. Evaluation plan

Provena should be able to report how often it is wrong. Two test sets:

1. **Public claim benchmark** (for example AVeriTeC or FEVER) for verdict quality: accuracy and macro-F1, compared against a simple baseline.
2. **Hand-labelled article pairs** (copy vs. independent) for copy detection: precision and recall, so MinHash thresholds are chosen from data, not guessed.

Every change to retrieval, clustering or verdict logic is re-run against these sets. Latency and cost per run are tracked too.

---

## 10. Security considerations

- The page fetcher must block requests to private and internal addresses (SSRF protection).
- Fetched web text is untrusted input to the LLM. Treat it as a prompt-injection risk: keep it clearly separated from instructions and never let it change pipeline behaviour.
- Rate-limit `POST /jobs` to protect third-party API quotas.

---

## 11. Limitations

- Provena cannot prove a claim true. It reports what independent evidence it found.
- Heavily rewritten copies are hard to detect; MinHash catches copying and near-copying, not paraphrase.
- "Earliest source found" is not necessarily the true origin. Publication dates are often missing or unreliable.
- Verdict quality is limited by what the search returns and by the model reading it. 
