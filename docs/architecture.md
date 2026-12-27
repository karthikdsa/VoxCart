# VoxCart architecture · Phase 1

VoxCart runs as one Python application. Streamlit handles interaction, LangGraph coordinates the work, and one database stores both conversation progress and simulated orders. The customer reviews every proposed change. The optional language model helps interpret text. Python code determines eligibility and applies approved changes.

[Open the scalable diagram](architecture.svg) · [Download the PNG](architecture.png) · [Run the project](../README.md)

![VoxCart workflow with parallel order and policy branches, review, execution and persistence](architecture.svg)

Solid arrows show control flow. Dashed arrows highlight dependencies. The persistence panel groups records by purpose. Streamlit reads threads and orders, the Order subgraph reads orders, and the executor writes orders and receipts. LangGraph saves progress throughout the workflow.

## Follow one exchange

Assume Maya has a freshly seeded order #1001. The shirt is size M and was delivered five days before the database was initialized.

```mermaid
sequenceDiagram
    actor C as Customer
    participant U as Streamlit
    participant G as Parent graph
    participant O as Order subgraph
    participant P as Policy subgraph
    participant D as Database
    C->>U: Exchange #1001
    U->>D: Create a thread for Maya
    U->>G: Invoke with thread ID, customer and text
    par Look up the order
        G->>O: Customer C1 and order 1001
        O->>D: Read customer's orders
        D-->>O: Order data and version
        O-->>G: Delivered, size M, version 0
    and Look up the rule
        G->>P: Exchange
        P-->>G: Delivered → Exchange requested
    end
    G->>D: Save pending action and order ID
    G-->>U: Ask for a different size
    C->>U: L
    U->>G: New turn on the same thread
    Note over G,P: Repeat both lookups and validate size L
    G->>D: Checkpoint proposal and review interrupt
    G-->>U: Show proposed M to L exchange
    Note over C,U: Customer can close and reopen the app here
    U->>G: Get state using the saved thread ID
    G->>D: Recover the paused workflow
    G-->>U: Restore approval controls
    C->>U: Approve
    U->>G: Resume with proposal ID and approval
    G->>D: Update version 0 to 1 and insert receipt atomically
    D-->>G: Commit succeeds
    G-->>U: Confirmation and receipt reference
    U-->>C: Exchange requested
```

The first question **ends a turn**. The next text message starts at the supervisor with the previous order ID and pending action. The review **pauses execution** inside the graph. Approve or Decline resumes that interruption with a structured decision. A message such as “yes” cannot submit an approval through the chat input, which is disabled during review.

## Components and decisions

### 1. Streamlit interface

[app.py](../app.py) lists the selected demo customer's orders and previous conversations. On the first message it creates a UUID and a thread title from the first 48 characters. It passes that UUID as `configurable.thread_id` on each graph invocation. The sidebar remembers the current selection in session state. Reopening a saved thread calls `graph.get_state()` to reconstruct its chat history and any pending review.

### 2. Supervisor and intent extraction

[voxcart/intent.py](../voxcart/intent.py) uses regular expressions for local classification and order-number extraction. With `OPENAI_API_KEY` set, ChatOpenAI receives the latest message and pending action. A Pydantic schema constrains the result to an allowed action, a size and an address. The default model is `gpt-4o-mini`, configurable through `OPENAI_MODEL`. Handled model failures keep the local result.

The supervisor in [voxcart/graph.py](../voxcart/graph.py) uses the previous order ID when the latest turn omits it. It appends the user message, clears the previous decision and routes the request. General help and policy questions go straight to the synthesizer. All other actions, including tracking, take the parallel path.

### 3. Independent subgraphs and shared state

The parent graph builds two reusable, single-node subgraphs. Both run in the same LangGraph step because the policy lookup needs only the action. It can start before the database returns an order. Each branch returns a distinct field, so neither overwrites the other's result. The edge from both branches to the synthesizer waits for both outputs.

| State fields | Purpose |
| --- | --- |
| `customer`, `text`, `history` | Selected account, current message and transcript |
| `action`, `mode`, `pending` | Intent, classification method and unfinished request |
| `order_id`, `size`, `address` | Details extracted or carried between turns |
| `order`, `rule` | Customer-scoped order snapshot and required/new status pair |
| `proposal`, `approved` | Candidate change and review result |

The Order subgraph reads the selected customer's orders and selects the requested ID. The Policy subgraph reads the in-code `RULES` mapping. Both are deterministic Python workers. Only intent classification can call a model.

### 4. Synthesis and eligibility

The synthesizer combines the results with product data. It can answer, ask for details, explain a denial or prepare a proposal. A proposal contains a new UUID, a copy of the modified order, the original version, the action and a readable summary. Building it leaves the stored order untouched.

| Request | Eligibility | Result after approval |
| --- | --- | --- |
| Return | Delivered within 30 days, inclusive | Return requested |
| Exchange | Same delivery window and a different listed size of the same product | Size updated and exchange requested |
| Refund | Same delivery window | Marked refunded for the full mock price |
| Cancel | Processing | Cancelled |
| Change shipping address | Processing, 5–160 characters including a digit and a letter | Address updated, still processing |

Tracking, help, clarification and rejection require no approval. Eligibility is checked at proposal creation. A long-delayed approval can cross the 30-day boundary because execution checks the version without recalculating the delivery window.

### 5. Human review and transaction safety

The review node calls `interrupt()` with the proposal ID and summary. Streamlit displays the choice and submits `Command(resume=...)`. Both choices reach the execution node. A decline, an incorrect proposal ID or a value other than explicit approval skips the write.

[Store.apply()](../voxcart/store.py) checks the customer, order ID and original version in one conditional update. If two conversations both read version 0, the first approved change increments it to 1. The second proposal cannot overwrite it. A receipt for the same proposal ID means an earlier attempt already committed, so the graph can safely report success after replay. A different proposal with a stale version receives a conflict message.

## What survives a restart

The app invokes LangGraph with `durability="sync"`. The checkpointer stores progress between steps. Application records and checkpoints live in the same selected database but use separate transactions. Order updates and their receipts commit together. The receipt bridges a possible crash between that commit and the next graph checkpoint.

| Location | Stored information | Used for |
| --- | --- | --- |
| LangGraph checkpoint tables | Thread state, pending interrupts and execution progress | Restoring a conversation and resuming work |
| `vc_threads` | UUID, customer, title, timestamp | Listing conversations for the selected customer |
| `vc_orders` | ID, customer, version, JSON order body | Current order details and competing-update checks |
| `vc_receipts` | Proposal ID and JSON details including approval time | Recognizing previously committed operations |
| Python constants | Two customers, four products, six initial orders and policy definitions | Seeding and evaluating demo requests |

The thread UUID identifies a **conversation**. The order number identifies a **purchase**. The proposal UUID identifies **one attempted change**. Two conversations may refer to the same purchase, so the order version matters even though every thread has a unique ID.

## Technology stack

Versions below reflect the inspected project environment. [pyproject.toml](../pyproject.toml) defines supported ranges and [uv.lock](../uv.lock) pins resolved packages.

| Technology | Role in VoxCart |
| --- | --- |
| Python 3.12 and `TypedDict` | Application runtime and shared graph state annotations |
| Streamlit 1.69.0 | Chat, customer selection, saved threads, order list and review buttons |
| LangGraph 1.3.6 | Parent StateGraph, conditional routes, parallel subgraphs, synchronization, interrupts and resume commands |
| langchain-openai 1.8.11 and Pydantic 2.14.4 | Optional ChatOpenAI integration and runtime validation of structured intent |
| Python `re` | Local classification, explicit order numbers and detail extraction |
| PostgreSQL 16 in [Compose](../compose.yaml), Psycopg 3.3.11 and langgraph-checkpoint-postgres 3.3.0 | Relational storage and PostgresSaver for durable graph execution |
| SQLite, Python `sqlite3` and langgraph-checkpoint-sqlite 3.2.0 | File-backed local demo and SqliteSaver |
| python-dotenv 1.2.5 | Loads database and model settings from the environment or local .env file |
| uv and Docker Compose | Reproducible Python dependencies and optional PostgreSQL provisioning |
| pytest 9.2.0, Streamlit AppTest and Ruff 0.17.8 | Workflow tests, simulated UI interactions, linting and formatting |

## Operational boundaries

- Without database configuration the app uses `voxcart.sqlite`. A PostgreSQL URI selects PostgreSQL. Each backend has its own history.
- The customer selector simulates identity. The customer approves their own request. A real staff review queue would require authenticated roles and a separate authorization check.
- The demo changes single-item order records. It does not issue payments, move inventory, buy shipping labels or contact a carrier. Voice input and output are outside Phase 1.
- Chat messages, addresses and proposals can persist in the database. When model routing is enabled the latest message can also leave the application. Use fictional data.
- See the [graph tests](../tests/test_graph.py) for restart, replay, conflict and policy cases, the [UI tests](../tests/test_app.py) for reopening reviews and the [intent tests](../tests/test_intent.py) for simulated model responses.

