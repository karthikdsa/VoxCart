# VoxCart · Policy and order assistance

**Phase 4 adds Text Chat, Cascaded Voice and Realtime Voice.** Set `VOXCART_PHASE=4` in `.env`, configure the Phase 3 OIDC accounts and server-side OpenAI key, then restart Streamlit and launch `uv run python -m voxcart.realtime`. The default remains Phase 2. The three modes appear after customer sign-in. All transactions are simulated.

[Voice setup and sequences](docs/phase4.md) | [Voice migration](migrations/004_voice.sql) | [Voice tests](tests/test_voice.py) | [Phase 3 diagram](docs/phase3.svg)

**Phase 3 is available with `VOXCART_PHASE=3`.** Customers confirm each item separately. Staff can approve, reject, modify or ask for information. The executor checks eligibility again before applying mock transactions. An admin can assign reviewers, publish thresholds and search audit history.

[Phase 3 setup and diagrams](docs/phase3.md) | [Approval migration](migrations/003_approvals.sql) | [End-to-end tests](tests/test_phase3.py)

## Phase 4 architecture

![VoxCart Phases 1 through 4 showing voice channels, the Supervisor, Order, Policy, Inventory, Refund Estimation and Synthesizer agents, policy retrieval, human approvals and controlled execution](docs/architecture.svg)

[Scalable SVG](docs/architecture.svg) | [High-resolution PNG](docs/architecture.png) | [Voice sequences](docs/phase4.md#recorded-voice-sequence)

## Phase 3 architecture

[Workflow details](docs/phase3.md#workflow-details) | [Review walkthrough](docs/phase3.md#walk-through-a-review) | [Decision and recovery sequence](docs/phase3.md#decision-and-recovery-sequence) | [Related links](docs/phase3.md#related-links)

Each proposed action has its own confirmation and review history. For example, a customer can exchange jeans while a manager reviews a jacket return from the same message. Phase 4 uses these same approval workflows for voice and text.

[Phase 3 SVG](docs/phase3.svg) | [Phase 3 PNG](docs/phase3.png) | [Approval tests](docs/phase3.md#verification)

## Preview Phase 3 without credentials

On the Phase 2 homepage, select **Explore Phase 3 approvals** or open the [local walkthrough](http://localhost:8501/?preview=phase3). Switch between four recorded outcomes for a fictional $288 refund and expand the sample audit history. The walkthrough reads only the bundled example. Reviewing active requests requires the authenticated setup below.

## Run Phase 3

1. Run `uv sync --locked`. Use a separate database from the legacy demos.
2. Follow the [OIDC setup](docs/phase3.md#run-the-application) to configure `.streamlit/secrets.toml`, the issuer and the server account map. Use distinct customer and manager accounts.
3. Set `VOXCART_PHASE=3`, `DATABASE_URL=phase3.sqlite` and `AUTO_INGEST=1` in `.env` for a local database. Start with `uv run streamlit run app.py --server.address 127.0.0.1`. The PostgreSQL alternative is `docker compose -p voxcart3 --profile phase3 up --build` with the matching database configuration.
4. Try **Refund #2003** on fresh data. Confirm as the customer, review as a manager and refresh the original chat. Try **Exchange my jeans for size L and return my jacket** to see independent workflows.

For a local demonstration without identity provider credentials, run `uv run pytest -q -s tests/test_phase3.py::test_evaluation`. This uses isolated test identities and temporary storage. No voice, real payments or external email are involved.

## Phase 2 overview

Phase 2 adds policy retrieval and item-level recommendations to the Phase 1 Streamlit and LangGraph application. It explains eligibility, estimates refunds and checks mock inventory. **Phase 2 never issues payments, changes orders, reserves stock or interrupts for approval.** A review indicator describes what a future workflow would require.

[Architecture overview](docs/architecture.md) · [Policy library](policies) · [Executable rules](config/rules.json) · [Evaluation labels](evaluation/cases.json) · [Phase 1 design](docs/phase1.md)

## Phase 2 architecture

![VoxCart Phase 2 workflow with parallel order and policy retrieval, hybrid search, optional inventory and refund checks, and item-level recommendations](docs/phase2.svg)

[Open SVG](docs/phase2.svg) | [Download PNG](docs/phase2.png) | [Explore the execution graphs](docs/phase2.md)

## Quick start with SQLite

Use Python 3.12 and uv in the project root. For this route, leave DATABASE_URL unset and use the default local embedding model. No API key or Docker installation is required.

```powershell
uv sync --locked
uv run python -m voxcart.knowledge
uv run streamlit run app.py --server.address 127.0.0.1
```

Open http://127.0.0.1:8501 and choose Maya Chen. On SQLite the app also runs incremental ingestion at first startup by default. A new thread appears after the first message. Reopen it from the sidebar after restarting to continue. SQLite uses voxcart.sqlite by default. A local .env file is loaded by the app and CLI, and existing shell variables take precedence.

## Try the recommendations

Examples assume freshly seeded orders. Delivery age advances with the calendar. A previous Phase 1 transaction may have changed an order.

| Message | Expected demonstration |
| --- | --- |
| Refund 1 unit #1001 | $32.00 less $4.00 discount plus $2.24 tax, giving $30.24 |
| Exchange #1001 | Ask for a variant. Reply L in the same thread |
| Swap #1001 for size XL | Sold out with alternatives |
| Refund #1001 and exchange it for size L | Two independent assessments |
| Return #2001 | Holiday purchase within 60 days |
| Return #1004 | Expired standard window, exception review required |
| Return #2002 | Final sale |
| Refund #2003 | $288.00 estimate requires human review |
| Refund #2004 | No remaining refundable balance |
| Refund #2007 | Separate results for two items |
| Return item 2 #2007 | Evaluate just the final-sale line |
| Cancel #1002 | Fulfillment check passes |
| Cancel #1003 | Already shipped |
| Change address #1002 to 72 Park Ave, Juneau, AK 99801 | Recalculated surcharge and additional confirmation |
| Replace damaged #1001 | Check stock and request a specialist photo review |
| What is your shipping policy? | General guidance with the applicable clause |
| Track #1005 | Unavailable to Maya. Select Jon Bell to view his order |

## PostgreSQL and pgvector

The Compose service uses PostgreSQL 16 with pgvector and a persistent named volume. Docker must be running. Copy the example only when creating a new configuration. Replace demo credentials consistently in both settings. The host port is 5433.

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
docker compose up -d --wait
uv run python -m voxcart.knowledge
uv run streamlit run app.py --server.address 127.0.0.1
```

For an existing PostgreSQL database, set DATABASE_URL to its connection URI. Install pgvector on the server and grant schema privileges. An administrator can create the vector extension beforehand. The CLI initializes existing application and LangGraph tables and applies the [idempotent migration](migrations/002_policy.sql). It creates versioned rag_documents, rag_chunks with vector embeddings, rag_ingestions, vc_decisions and vc_evaluations. SQLite uses JSON arrays for vectors. Changing databases does not transfer histories. Back up an existing volume before changing server images.

## Policy ingestion and updates

The [CLI](voxcart/knowledge.py) treats its directory as the complete active corpus. It validates sources before committing updates. Each policy ID and integer version must be unique. Unchanged documents are skipped. Replacing a source updates its chunks atomically. Removing a source retires that version from searches. Keep older versions in the directory with their effective dates if they should remain searchable.

```powershell
uv run python -m voxcart.knowledge --directory policies
uv run python -m voxcart.knowledge --reindex
```

- Markdown and plain text accept JSON metadata between two lines containing three hyphens, followed by the document body. See [the return policy](policies/return_policy.md).
- TXT and text-based PDF sources without a header use a sibling JSON metadata file such as return.pdf.meta. Scanned images require OCR before ingestion.
- JSON files contain a metadata object and a content string. Start each clause with a heading such as `# RET-1 Standard returns`. The first heading token identifies the clause. Long clauses split into overlapping word windows. Metadata stays attached through the document and version keys.
- For a revision, review the wording and terms, assign the new version and effective dates, and update the corresponding ID, version, clause, terms and reviewed digest in [rules.json](config/rules.json). Commit document and rule changes together. Re-index and run the tests. Updating the digest is a human review step. Ingestion never updates the trusted manifest.
- To inspect the normalized digest for a reviewed source, run the following command.

```powershell
uv run python -c "from pathlib import Path; from voxcart.knowledge import load_source; print(load_source(Path('policies/return_policy.md'))[2])"
```

## Configuration

See [.env.example](.env.example). Restart Streamlit after changing settings. Re-index when changing embedding models or chunking.

| Setting | Behavior |
| --- | --- |
| VOXCART_PHASE | 2 by default for recommendations. Use 3 for authenticated approval workflows or 1 for the original isolated demo |
| DATABASE_URL | PostgreSQL URI or SQLite file path |
| AUTO_INGEST | 1 enables startup synchronization. Defaults to 1 for SQLite and 0 for PostgreSQL |
| POLICY_DIR, RULES_FILE, COMMERCE_FILE | Paths to the corpus, reviewed rules and mock catalog, customer profiles and inventory |
| CHUNK_SIZE, CHUNK_OVERLAP | Defaults of 180 and 20 words. Overlap must be smaller than size |
| TOP_K, RERANK | Six distinct clauses by default. Set RERANK to 1 for primary-category preference |
| EMBEDDING_MODEL | local uses deterministic feature hashing with a small synonym map. Set text-embedding-3-small for OpenAI semantic embeddings |
| OPENAI_API_KEY, OPENAI_MODEL | Optional structured intent classification, default gpt-4o-mini. A key is required for OpenAI embeddings |
| MODEL_TIMEOUT | Model timeout in seconds, default 12, with up to two retries |
| DIAGNOSTICS_TOKEN | Blank disables developer diagnostics. Set a strong private token and enter it in the sidebar to inspect timings, rules, retrieval scores and ranks |

Local vectors are a reproducible offline approximation. With OpenAI enabled the intent model receives the latest masked message segments and pending action. The embedding API receives policy chunks and rewritten queries. Embedding failures prevent the affected recommendation. Handled classification failures use local rules.

## Execution and limits

The parent graph runs independent order and policy branches. The Policy subgraph filters the corpus, computes vector and BM25 rankings in parallel and combines them with reciprocal rank fusion. The synthesizer joins validated facts, structured evidence, stock and estimates. The deterministic rule engine emits a decision per request and item. The [workflow diagrams](docs/phase2.md) describe state, checkpoints and audit boundaries.

All monetary values in the service layer are integer cents. Discounts and tax are allocated across units, with leftover cents applied to earlier units. Prior refunds cap the remaining amount. Exchanges estimate the difference between variant list prices. The mock commerce file supplies fulfillment age, stock, payment allocations, holiday flags and identity verification. A purchase date, when supplied, takes precedence over the holiday flag. The US address check validates format and state code only. It does not verify deliverability.

Use only fictional data. In Phase 2 the customer picker simulates identity. Diagnostics use a shared development token. This is a local demo without production authentication. Recognized addresses, emails and long numbers are masked before checkpointing. Free text can still contain personal information. Logs use correlation IDs and omit chat text. Order identifiers, decision details and chat state persist in the configured database.

The existing Python API `build(store, saver)` retains Phase 1 behavior. Phase 2 callers use `build(store, saver, phase=2)`, a customer-owned thread created by Store.create, and `voxcart.context.prepare(customer, text)` before invoking the graph. The UI separates conversations by phase. Phase 1 can write simulated orders, so use a separate demo database to preserve an untouched Phase 2 dataset.

## Tests and evaluation

```powershell
uv run pytest -q
uv run ruff check app.py voxcart tests evaluation
uv run python -m evaluation.run
```

Most tests use temporary SQLite files. On 64-bit Windows (AMD64), uv installs the pgserver development dependency. The vector integration test automatically starts a password-protected PostgreSQL server on a temporary loopback port, creates voxcart_vector_test, loads pgvector and removes the cluster after the test. Run just this check with `uv run pytest -q tests/test_phase2.py::test_postgres_vector`. This leaves the Streamlit database unchanged.

To override the temporary server or run the vector test on another platform, create a dedicated disposable database ending in /voxcart_vector_test on a PostgreSQL server with pgvector installed. Set VECTOR_TEST_URL in the shell before running pytest. The test user needs permission to create the vector extension or an administrator must enable it beforehand. The legacy graph tests optionally use VOXCART_TEST_URL ending in /voxcart_test and reset orders there. Never point either at production.

The evaluation script uses a fresh SQLite database, environment variables from the shell and [18 labeled cases](evaluation/cases.json). For offline evaluation leave OPENAI_API_KEY unset and EMBEDDING_MODEL local. It reports intent and decision accuracy, citation-set agreement, refund accuracy on labeled amounts, retrieval precision among returned results up to K, recall, mean reciprocal rank and end-to-end P50/P95 invocation latency. The groundedness proxy checks sufficient evidence, expected reason, citation presence, decision and applicable amount. This is a deterministic consistency check. It does not measure free-form factuality or generalization beyond these examples.
