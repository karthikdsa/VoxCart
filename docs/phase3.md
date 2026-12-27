# Phase 3 · Human approval and controlled execution

[Setup](#run-the-application) · [Architecture](#architecture) | [Workflow details](#workflow-details) | [Decision and recovery](#decision-and-recovery-sequence) | [Related links](#related-links) · [Tests](#verification) · [Phase 2 retrieval](phase2.md)

Use fictional information. All commerce operations, warehouse checks and email deliveries are simulated. The default application mode remains Phase 2. Use a separate Phase 3 database and keep the unauthenticated legacy demos isolated from it.

## Run the application

1. Install Python 3.12 and uv. Run `uv sync --locked` in the repository root.
2. Register a confidential OpenID Connect client with the callback `http://localhost:8501/oauth2callback`. Configure your provider to issue an ID token with issuer, subject and expiry claims. Use different subjects for the customer and reviewer.
3. Copy [.streamlit/secrets.example.toml](../.streamlit/secrets.example.toml) to `.streamlit/secrets.toml` if the latter does not exist. Supply the discovery URL, client credentials and a fresh random cookie secret. Generate the secret locally with `uv run python -c "import secrets; print(secrets.token_urlsafe(48))"`. Never commit the resulting file.
4. Create or update `.env` using [.env.example](../.env.example). Set `VOXCART_PHASE=3`. Set `VOXCART_ISSUER` to the exact verified issuer. In `VOXCART_ACCOUNTS`, replace each example key with the corresponding provider subject. Each account needs a unique opaque internal ID. Only customers have a customer binding, either C1 or C2. Keep the account map server-side. Do not enable trusted identity headers from untrusted clients.
5. Choose one storage option below. Open http://localhost:8501 and sign in. Without an identity provider, use the isolated test suite to exercise both sides of the workflow.

### SQLite with local embeddings

Set `DATABASE_URL=phase3.sqlite`, `AUTO_INGEST=1` and `EMBEDDING_MODEL=local`. Leave the OpenAI key empty for offline routing. Run `uv run streamlit run app.py --server.address 127.0.0.1`.

### PostgreSQL with pgvector

Set the database URI and password as shown in the example. For Compose use a random URL-safe password. Use a dedicated Compose project to separate volumes. Run these commands in PowerShell.

```powershell
docker compose -p voxcart3 up -d --wait postgres
uv run python -m voxcart.knowledge
uv run streamlit run app.py --server.address 127.0.0.1
```

Alternatively run both services with `docker compose -p voxcart3 --profile phase3 up --build`. The optional app service mounts the OIDC secrets read-only, connects to the internal PostgreSQL host and enables ingestion. Stop any other processes using ports 8501 or 5433 first.

The first authenticated app run initializes the existing LangGraph saver, seeds mock orders and applies [003_approvals.sql](../migrations/003_approvals.sql) and audit triggers. Use a fresh dataset for the examples. Seeding preserves existing orders, even when a previous fixture used different inspection data.

## Walk through a review

1. Sign in as a C1 customer and send **Refund #2003**. The fresh fixture represents three received and inspected bags worth $288. Confirm the displayed terms. Save the request ID.
2. Start a different conversation, or restart the app. Use a separate browser profile for a manager. Search by request ID in the approval dashboard. Inspect the eligibility result, original order, citations, amount and confirmation history.
3. Select **Approve** and **Submit decision**. The decision and a durable signal commit together. The worker resumes the original action, rechecks policy and order facts, and records a mock refund.
4. Reopen the customer's original conversation and choose **Refresh status**. The request includes a reference and notification history. The admin can search the request ID in **Search audit history**.

| Try on fresh data | What to expect |
| --- | --- |
| Exchange my jeans for size L and return my jacket | Separate reviews of #2010 and #2011. Confirm each independently. The jeans can complete while the jacket awaits an exception. |
| Return #1001 | Confirmation opens a return. An admin can filter for completed returns and record receipt and passed inspection. A subsequent refund requires its own confirmation. |
| Partial refund #2003 | The manager modifies the proposed cents. The customer confirms the new version before staff can approve it. |
| Damaged #1001 | Supply a fictional photo reference. Staff can request more information before approving a replacement. |
| Cancel #1002 | Processing requires staff review and current fulfillment clearance. An admin can assign this to an agent. |
| Change address #1002 to 72 Park Ave, Juneau, AK 99801 | A shipping price change requires review. The mock stores a state-prefixed destination token and shipping amount. |
| I dispute the return decision #2002 | Staff may investigate and explain the denial. Final sale stays blocked. |

## Architecture

![VoxCart Phases 1 through 3 showing the Supervisor, Order, Policy, Inventory, Refund Estimation and Synthesizer agents, policy retrieval, human approvals and controlled execution](phase3.svg)

[Scalable SVG](phase3.svg) | [High-resolution PNG](phase3.png)

### Workflow details

1. **Verify the account.** The server maps the signed-in identity to a customer, reviewer or admin. Customers can access only their own orders.
2. **Assess each item.** The supervisor runs order lookup and policy retrieval in parallel. The workflow checks inventory or estimates a refund where needed. Missing details go back to the customer.
3. **Confirm the proposal.** Each actionable item pauses in its own LangGraph thread. Declining ends that proposal. Confirming sends it to staff review or directly to the executor according to the approval rules.
4. **Resolve staff review.** An authorized reviewer can approve, reject, ask for evidence or modify the terms. Changed terms require a new customer confirmation. Other items can proceed independently.
5. **Resume and verify.** The executor checks the latest authorization and order conditions. A successful mock transaction and its receipt are saved together. After a restart, recovery checks the ledger and checkpoints before resuming work.

See the [review walkthrough](#walk-through-a-review) for sample orders and the [decision and recovery sequence](#decision-and-recovery-sequence) for the handoff between services.

```mermaid
flowchart TD
    OIDC[OIDC verified identity] --> RBAC[Server account and role mapping]
    RBAC --> C[Customer chat]
    RBAC --> D[Staff queue]
    RBAC --> A[Admin controls and audit]
    C --> P[Phase 2 supervisor]
    P --> O[Order lookup]
    P --> R[Policy retrieval]
    O --> J[Join evidence and compute stock or refund]
    R --> J
    J --> B[Eligibility and approval rules]
    B -->|Clarify or block| C
    B -->|One durable thread per action| W[Customer confirmation interrupt]
    W -->|Confirmed, staff needed| H[Staff review interrupt]
    W -->|Confirmed, no staff required| X[Controlled executor]
    D --> L[(Approval ledger and outbox)]
    C --> L
    A --> L
    L --> G[Resume by thread and interrupt ID]
    G --> H
    G --> W
    H -->|Approved| X
    H -->|Modified terms| W
    H -->|More information| I[Customer supplies evidence]
    I -->|Reevaluate unchanged terms| H
    H -->|Rejected or expired| N[Notification history]
    X --> V{Fresh checks pass?}
    V -->|Yes| M[Atomic mock transaction and receipt]
    V -->|No| N
    M --> N
    N --> C
    W -.-> S[(LangGraph checkpoints)]
    H -.-> S
```

The [parent graph](../voxcart/workflow.py) uses the existing order, hybrid policy, inventory, refund and eligibility stages. Each eligible line receives its own request ID, workflow UUID and idempotency key. A conversation ID groups actions across turns. The correlation ID groups the lines from one message. A unique correlation and position pair makes parent replay safe. A bounded pool starts child graphs and returns once they pause or finish. No worker waits for a human.

The [approval engine](../voxcart/approval.py) uses deterministic rules. Missing details trigger clarification. Denied requests stay blocked. Policy conflicts and disputed denials create investigation-only cases. Ordinary proposals require customer confirmation. Only after confirmation can a request qualify for execution without a reviewer. The LLM has no write tools.

The admin publishes versioned controls for the exchange threshold, agent limit, cutoff margin, expiry and risk categories. Defaults are $250, $250, one hour, 24 hours and an empty category list. Refunds above the reviewed REF policy limit require a manager. Change that limit in the reviewed policy and manifest together, re-index and publish a new controls revision. Existing requests with outdated controls stop at execution. Only late **returns** can receive a window exception. Late refunds and exchanges can be investigated. Damage requires evidence and reviewer comments.

## Decision and recovery sequence

```mermaid
sequenceDiagram
    actor Customer
    participant App as Streamlit
    participant DB as Approval ledger
    participant Graph as Action graph
    actor Staff
    participant API as Mock commerce
    Customer->>App: Confirm request version
    App->>DB: Save confirmation and enqueue generation
    App->>Graph: Resume customer interrupt
    Graph->>DB: Read authoritative status
    Graph-->>App: Staff interrupt with request payload
    Note over App,DB: The app may restart here
    Staff->>App: Submit decision and comments
    App->>DB: Lock row and verify role, version, status and expiry
    DB-->>App: Commit decision, history and outbox
    App->>Graph: Command with interrupt ID on same thread
    Graph->>DB: Reload latest decision and confirmation
    alt Modified
        Graph-->>Customer: New version needs fresh confirmation and review
    else More information
        Graph-->>Customer: Collect evidence and reevaluate
    else Rejected or expired
        Graph-->>Customer: Notify without an order update
    else Approved
        Graph->>API: Revalidate and execute with idempotency key
        API->>DB: Commit order, reservation, receipt, audit and notifications
        Graph-->>Customer: Reference visible on refresh
    end
```

[Review commands](../voxcart/review.py) derive reviewer identity from the authenticated server session. Support agents see assigned cases within their authority. Managers may review either tier. Admins manage configuration, assignments, simulated inspection and audit access. Customers are scoped to their own data. Changes to quantity, exchange SKU or refund cents produce a new version. The original approval cannot authorize the revision. Evidence-only resubmission checks that terms are unchanged.

[Recovery](../voxcart/hitl.py) runs on authenticated app reruns and after decisions. It claims an outbox generation using a two-minute lease. A crash leaves the signal available once the lease expires. Missing checkpoints rebuild from the business record. A resume message only wakes the graph. It cannot authorize a write. Expiry is evaluated on interaction, recovery and execution. Rejected, expired, failed and stale cases require a fresh request.

[The executor](../voxcart/executor.py) checks the confirmed payload, reviewer record, current account role, effective policy, limits, quantity, order status, inventory reservations and refund balance. PostgreSQL locks the order and controls during the write. SQLite uses an immediate write transaction. Mock commerce operations share a database transaction with the execution receipt. Ambiguous timeouts are reconciled by receipt key. A missing local receipt after rollback is recorded as failure. A future external payment API would need its own authoritative reconciliation endpoint.

[The ledger](../voxcart/ledger.py) records immutable audit events, lifecycle transitions, in-app messages and simulated email rows. Audit events use internal IDs and reason codes. Free-form messages and evidence can still contain personal information despite masking. Use fictional references only. No external email or payment is sent.

## Related links

- [Phase 3 architecture](#architecture) | [SVG](phase3.svg) | [PNG](phase3.png) | [Current architecture](architecture.md)
- [Run Phase 3](#run-the-application) | [Review walkthrough](#walk-through-a-review) | [Verification](#verification) | [End-to-end tests](../tests/test_phase3.py)
- [Approval rules](../voxcart/approval.py) | [Customer and reviewer dashboard](../voxcart/dashboard.py) | [Review decisions](../voxcart/review.py)
- [Interrupt and resume](../voxcart/hitl.py) | [Controlled executor](../voxcart/executor.py) | [Audit ledger](../voxcart/ledger.py) | [Database migration](../migrations/003_approvals.sql)
- [Phase 2 policy retrieval](phase2.md) | [Phase 4 voice integration](phase4.md) | [Project overview](../README.md)

## Verification

```powershell
uv run pytest -q
uv run pytest -q -s tests/test_phase3.py::test_evaluation
uv run ruff check app.py voxcart tests evaluation
```

The evaluation uses seven scripted workflows, including four staff reviews, and counts graph resumptions, receipts, replays, unauthorized executions, required event coverage and time from queue entry to a scripted decision. These timings measure test automation. They do not predict human response times. The UI tests substitute authenticated principals. The PostgreSQL test uses the repository's disposable pgvector fixture. Outside Windows, supply a fresh dedicated VECTOR_TEST_URL ending in /voxcart_vector_test. Never run the tests against customer data.

