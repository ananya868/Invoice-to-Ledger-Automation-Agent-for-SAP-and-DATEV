# Invoice Automation Agent for SAP and DATEV

An AI agent that takes a supplier invoice from arrival to booking. It reads the invoice, checks it
against the purchase order and the goods receipt, picks the bookkeeping account, decides whether a
manager has to approve it, and books clean invoices automatically into mock SAP and DATEV endpoints.
Anything that fails a check goes to a human review queue with a plain-language explanation.

Built for the German accounts-payable setting: German VAT rules (19%, 7%, 0%, reverse charge under
§13b UStG), Skonto payment terms, USt-IdNr and IBAN checks, and German-language reviewer notes.

## Demo video

[ 🎬 Demo video coming here (57 seconds: one invoice booked automatically, one stopped for a price mismatch).](https://github.com/user-attachments/assets/e0f9f3ae-7696-4152-9e31-ec1db1068df0)

## The problem

A mid-size German company receives thousands of supplier invoices a month. An accounts-payable clerk
reads each one, types it into SAP or DATEV, checks it against the order and the delivery, chooses the
account, gets approval if needed and books it. Industry figures put this at 8 to 12 minutes and
EUR 12 to 25 per invoice, and slow processing means early-payment discounts (Skonto, usually 2 to 3%)
are often missed.

## How it works

```
invoice (PDF or XML)
  -> extract            read the fields (XML parsed directly, PDF text structured by an LLM)
  -> resolve vendor     match to the vendor master: tax ID > IBAN > fuzzy name (forced to review)
  -> validate           three-way match per line + duplicates + fraud signals + VAT + data quality
       matched   -> GL code -> approval -> post to mock SAP / DATEV
       exception -> LLM writes a German note for the reviewer -> review queue
       hold      -> waits for the goods receipt (not a rejection)
```

The pipeline is a LangGraph state machine. The important design choice is the split of work:

- **The LLM reads and writes.** It structures PDF text into a strict Pydantic schema, suggests the GL
  account from the vendor's past bookings (few-shot), and writes the reviewer note.
- **Plain Python rules make every financial decision.** Matching, tolerances, duplicate and fraud
  checks, VAT validation and approval routing are deterministic and auditable. The LLM never decides
  whether money is paid.

### What gets checked

27 exception codes in total: 25 that block auto-posting, 1 hold (goods not received yet) and 1 flag
that is recorded but doesn't block. An invoice can carry several at once.

| Area | Checks |
|---|---|
| Matching (`app/rules/matching.py`) | price variance (±2% or ±EUR 5, whichever is greater), quantity variance (±5%), over-billing, line amount arithmetic (±EUR 0.02), no PO, no PO line, PO closed or cancelled, no goods receipt (hold), rejected goods receipt |
| Vendor and fraud (`vendor_resolution.py`, `fraud.py`) | vendor not resolvable, IBAN changed, tax ID mismatch, vendor blocked or under review, amount outlier (>3x vendor average), new vendor with high-value invoice |
| Duplicates (`duplicates.py`) | same invoice number, or same amount + date + vendor under a different number |
| Tax (`tax.py`) | invalid VAT rate, tax arithmetic, reverse charge without its conditions, import VAT (always to a human) |
| Data quality (`data_quality.py`) | missing mandatory fields, invoice dated before the PO (flag), currency mismatch, low extraction confidence |
| Approval | under EUR 5,000 and clean: auto-post. Above: waits for a manager |

All tolerances and thresholds live in `app/config.py`, not in the rule code.

### Audit trail

Every pipeline step writes an audit entry. Entries form a hash chain (each entry includes the hash of
the one before), so editing or reordering an entry is detectable with
`python -m scripts.verify_audit_log`. Limits: deleting entries from the end, or recomputing the whole
chain, is not detectable without an external anchor, and this is not a certified GoBD archive.

## Results

All numbers come from actual runs. The test data is synthetic, generated with a known correct answer
for every invoice.

### Correctness: 10,000 synthetic invoices

Run sequentially on a local model (`qwen2.5:7b` via Ollama), 150 core vendors plus small dedicated
pools for the fraud and tax cases.

| Metric | Result |
|---|---|
| Final outcome matches the expected one | 9,997 / 10,000 (99.97%) |
| Problem detection (any exception yes/no) | precision 1.000, recall 0.9995 |
| Categories at 100% | 28 of 29. `price_variance` scored 148/150; both misses were mislabeled test cases (the price change was under the EUR 5 floor, so the pipeline was right) |
| Auto-posted (touchless) | 65.00% |
| Latency per invoice | avg 1.72 s, p95 2.73 s, p99 3.33 s |
| Total | 4.77 hours, 6.19M tokens, no API cost (local model) |
| Crashes | 1, root-caused (a column too short for a fallback label) and fixed |

How to read this honestly:

- The corpus was written against the same rules the pipeline implements, so these scores show the
  rules are implemented as specified. They are not a measure of accuracy on real-world invoices.
- The 65% touchless rate is the share of clean, under-threshold invoices the corpus was built with.
  It shows clean invoices weren't wrongly stopped. It is not a prediction for a real company.
- The LLM chose the GL account for 7,347 of 7,500 matched invoices (the rest used the PO's
  account). Whether the chosen account was correct, and field-level extraction accuracy, were not
  measured.

### Hosted model

The same pipeline runs on Groq (`openai/gpt-oss-20b` for reading and coding, `openai/gpt-oss-120b`
for reviewer notes) with only a `.env` change. In the live demo runs: 1.2 to 3.1 seconds and about
2,900 tokens per invoice, roughly USD 0.0003 to 0.0006 in API fees. It has also been run with OpenAI
`gpt-4o-mini`. Claude models are supported through the same layer but not yet tested.

### Load test

Locust, 50 concurrent users for 4 minutes against `POST /invoices/submit` (10 worker threads, local
Ollama): 168 requests, 0 failed requests, p95 latency 85 s.

What it showed:

- **Bottleneck: the LLM backend.** Ollama served one request at a time, so all workers queued behind
  it (latency climbed steadily through the run). The fix is model capacity (parallel inference or a
  hosted model), not more application threads.
- **A duplicate-check race** (two copies of one invoice arriving together could both pass) was found
  and fixed with a Postgres advisory lock per vendor and invoice number.
- **An audit-chain race** was found afterwards: concurrent writes forked the hash chain. Fixed by
  chaining entries at commit time under a single advisory lock. Verified with 100 simultaneous
  submissions and 25 threads across 5 processes (1,000 commits): 0 forks. Entries written before
  the fix still contain the old forks.
- The throughput from this run is not a meaningful figure (the test re-submitted the same files, and
  it ran on a single local model), so it isn't quoted here. The load test has not been re-run since
  the audit fix.

## Demo

`frontend/` is a Next.js page that runs one invoice through the real pipeline and animates each step
live: the invoice being read, the supplier lookup, the three-way comparison, the account choice,
approval, and the booking or the reviewer note. It is a demo view, not a working review queue.

## Running it

Needs Docker Desktop, Python 3.12, Node.js, and either a local Ollama model or an API key for a hosted
model (Groq has a free tier).

One-time setup (PowerShell, from the project folder):

```powershell
python -m venv ia_env
.\ia_env\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env       # then set the model lines and your API key
docker compose up -d         # Postgres on localhost:5432
.\ia_env\Scripts\python.exe -m scripts.init_db
cd frontend; npm install; cd ..
```

Start (two terminals):

```powershell
.\ia_env\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

```powershell
cd frontend; npx.cmd next dev -p 3100
```

Open http://localhost:3100, pick an invoice type and press Run.

Other entry points:

| What | Command |
|---|---|
| One XML invoice through the pipeline | `python -m scripts.generate_incoming_invoice`, then `python -m scripts.run_pipeline data/incoming/INV-<number>.xml` |
| One test case per exception type (28 scenarios) | `python -m scripts.test_exception_scenarios` |
| 10,000-invoice benchmark (resumable) | `python -m scripts.generate_benchmark_corpus`, then `python -m scripts.run_benchmark --labels data/benchmark/labels.jsonl --results data/benchmark/results.csv --run-label run1 --resume` |
| Load test | `python -m scripts.generate_loadtest_corpus`, then `python -m locust -f locustfile.py --headless -u 50 -r 10 --run-time 4m --host http://127.0.0.1:8000` |
| Check the audit chain | `python -m scripts.verify_audit_log` |
| Record the narrated demo video | `python -m scripts.make_demo_video` (needs `pip install edge-tts playwright imageio-ffmpeg` and Chrome) |

Mock ERP endpoints: `POST /sap/miro/postings`, `POST /datev/buchungsstapel`.

## Tech stack

LangGraph, FastAPI, PostgreSQL, SQLAlchemy, LiteLLM (any provider: Ollama, Groq, OpenAI, Anthropic),
Pydantic, pdfplumber, Langfuse hooks, Locust, Next.js + TypeScript + Tailwind.

## Scope and known limitations

- **XML input** is a simplified invoice XML, not full XRechnung or ZUGFeRD yet.
- **Out of scope:** scanned or photographed invoices (needs OCR), outgoing invoices, payment execution,
  multi-invoice PDFs, currency conversion.
- **Approval** has one manager tier. The CFO tier is not built.
- **Mock SAP/DATEV endpoints** accept any existing invoice id when called directly, including repeat
  postings. The pipeline itself only posts cleared invoices once.
- **Duplicate locking** covers the same invoice number. Two copies with different invoice numbers
  arriving at the exact same moment are not locked against each other and could both pass.
- **Langfuse** tracing is wired in but has not been run against a live Langfuse account.
- **No automated test suite** yet. Correctness is checked by the scenario script and the benchmark.
