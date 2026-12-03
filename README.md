# MWI Investigator: RAG system for RAG-Quest 2026

This system answers investigation questions about **Media Wave Interactive (MWI)** from the competition dataset. It covers the SQLite DB, six log files, emails, Slack, 30 documents and two email attachments. The app asks the model to cite its claims and checks that references resolve to source records. Examples of citation formats include

```
[DOC: MWI_Creator_Monetization_Policy_v4.pdf#p2]   [SQL: payouts:PAY-8801]   [LOG: cloud_acl_audit.json:7108]
[EMAIL: EM-0014]   [SLACK: SL-0197]
```

## Quick start on Debian or Linux

From inside the project folder, create a virtual environment and install the dependencies.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Open `.env` and fill in `OPENAI_API_KEY` with your Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey). The app uses Google's OpenAI-compatible endpoint, so the adapter and key field use OpenAI names. The default model is `gemini-3.5-flash-lite`. Set `LLM_MODEL` if your Gemini account uses a different model that supports tool calling. Keep `.env` out of Git.

Build the local search index, run the offline smoke test, and start the app.

```bash
python ingest.py
python tests/test_agent_plumbing.py
streamlit run app.py
```

Open [the app](http://localhost:8501). The dataset lives in `data/mwi_dataset-main/`. Indexing and the scripted smoke test run without calling Gemini. Live answers require a valid key and internet access. Each person running from a fresh clone supplies their own key. The sidebar keeps conversations for the current browser session. **New chat** starts a separate conversation, and **Clear chat** empties the selected conversation.

## Competition batch mode

```bash
python answer_batch.py questions.json answers.json --csv answers.csv
#   questions: ["q1", ...]  |  [{"id": "Q1", "question": "..."}]  |  CSV with a `question` column  |  .txt one per line
#   saves after every question; add --resume to continue after an interruption, --trace to include tool traces
```

Each output row has `answer`, `citations` (verified and normalized), `invalid_citations`, `unseen_citations`, `elapsed` and `usage`.

## Evaluation

```bash
python evaluate.py tests/gold_questions.json                      # runs the system live on the gold set
python evaluate.py gold.json --pred answers.json --judge          # score a batch output (+ LLM-as-judge)
```

Gold format: `[{"id", "question", "expected_answer", "expected_citations": [...]}]`. The script reports:

- **Answer metrics:** key-fact recall (IDs, numbers, dates and amounts from the gold answer), token F1, and an optional judge score.
- **Citation metrics:** strict precision, recall and F1 on normalized citations, plus a lenient version (same doc file, or a log line within ±2).

`tests/gold_questions.json` contains 12 hand-verified questions covering SQL, logs, email+Slack, policy pages and multi-hop chains.

## Architecture

```
                         ┌──────────────── ingest.py ────────────────┐
 documents (pdf/docx/md/txt) → page / section chunks  ─┐
 emails.json + attachments   → 1 chunk per email      ─┤   BM25 (sparse, pre-weighted CSR)
 slack/messages.json         → 1 chunk per message    ─┼─► dense vectors (BGE / fastembed / TF-IDF-LSA)
 logs/*                      → 6-line windows         ─┤   entity index (EMP-, CR-, PAY-, INC-, IPs, buckets…)
 SQLite rows                 → 1 text chunk per row   ─┘   line-level BM25 over all 48k log lines
 SQLite + parsed logs        → index/query.db (read-only SQL: tables + log_lines, log_gifting_events, …)
                         └────────────────────────────────────────────┘

 question ─► agent (Claude / any OpenAI-compatible LLM, native tool calling, ≤ N steps)
               tools: search_all · search_documents · search_emails · search_slack · search_logs · search_database
                      lookup_entity · run_sql · grep_logs · read_source · list_documents · calculate
          ─► answer with citations ─► citation verifier (exists? page/line/PK valid? actually retrieved?)
                                       └─ one automatic repair round if anything is invalid or never retrieved
```

**Retrieval** is hybrid. Four ranked lists (BM25, dense, exact-ID and line-level log BM25) are fused with Reciprocal Rank Fusion. A cross-encoder reranker (`BAAI/bge-reranker-base`) then rescores the top 40, keeping at most 2 chunks per document and one slot for each source type.

Names are mapped to IDs before lookup: "PixelQueen", "Priya Sharma" or "NovaTalent Agency" in a question triggers the exact-ID path for CR-715, EMP-040 or AG-09. CIDR blocks such as `185.220.101.0/24` match every IP in that block.

**Structured facts come from SQL, not from guessing.** `run_sql` is read-only: the file opens with `mode=ro`, `query_only` is on, a SQLite authorizer allows reads only, only one SELECT/WITH statement is accepted, and there is a timeout and a row limit. It queries the original tables and the parsed logs together, with physical `line_no` kept so log rows can be cited as `[LOG: file:line]`. Each result row carries its own ready-made citation.

**Arithmetic and time differences** go through `calculate`, which supports `hours_between(...)` and similar, or through SQL. The model never does them in its head.

## Model settings

The starter configuration uses Gemini for answers and a local TF-IDF/LSA index for retrieval. It disables the optional cross-encoder reranker. These choices keep the setup free of local model downloads.

To try neural embeddings later, install `sentence-transformers`, set `EMBED_BACKEND=sentence-transformers` and `EMBED_MODEL=BAAI/bge-small-en-v1.5` in `.env`, and rebuild the index. To try the optional reranker, set `USE_RERANKER=true`.

## Project layout

```
config.py            settings (env / .env)
ingest.py            builds index/ (chunks, BM25, dense vectors, entity map, query.db)
app.py               Streamlit UI
answer_batch.py      competition batch answering
evaluate.py          accuracy + citation precision/recall
rag/loaders.py       PDF/DOCX/MD/TXT, email, Slack, log and DB loaders; parsed-log SQL tables
rag/index.py         BM25, dense, entity index, aliases, persistence
rag/embeddings.py    sentence-transformers / fastembed / TF-IDF-LSA embedders + cross-encoder reranker
rag/retriever.py     hybrid search, RRF, reranking, diversification
rag/sql_tool.py      read-only SQL with per-row citations + schema description
rag/tools.py         agent tools
rag/llm.py           Anthropic + OpenAI-compatible providers (native tool calling)
rag/agent.py         multi-hop loop, single-pass mode, citation repair
rag/citations.py     citation parsing, resolution to exact source text, verification
rag/prompts.py       system prompts (dataset map generated from the index)
tests/               gold questions, offline retrieval check, scripted-LLM agent test, fake OpenAI server
```

## Offline tests (no API key needed)

```bash
python tests/test_agent_plumbing.py     # agent loop + citation repair with a scripted LLM
python tests/retrieval_eval.py          # how much gold evidence the first retrieval step surfaces
python tests/fake_openai_server.py 8765 &   # then LLM_PROVIDER=openai OPENAI_BASE_URL=http://127.0.0.1:8765/v1 LLM_MODEL=fake ...
```

## Tips for the competition

- Put exact IDs in your questions when you have them (CR-208, PAY-8801, INC-2026-019). They trigger the exact-match path.
- For hard multi-hop questions, set `MAX_AGENT_STEPS` to 10–12 in `.env` and compare the results with your current Gemini model.
- Open **Sources** to check the evidence cited in an answer.
- DOCX, MD and TXT files have no pages, so they are cited by section (e.g. `Partner_Contract_Guidelines.docx#s3.1`). If the organizers want a different locator style for those files, change `_section_id` in `rag/loaders.py`.
