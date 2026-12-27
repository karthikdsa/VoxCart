# VoxCart Phase 2 architecture

[Setup and examples](../README.md) · [Architecture overview](architecture.md) | [Phase 2 PNG](phase2.png) | [Phase 1 architecture](phase1.md)

![VoxCart Phase 2 workflow with parallel order and policy retrieval, hybrid search, optional inventory and refund checks, and item-level recommendations](phase2.svg)

## Application and data boundaries

```mermaid
flowchart LR
  Customer --> UI[Streamlit chat]
  UI --> Mask[Mask input and validate address format]
  Mask --> Graph[LangGraph recommendation workflow]
  Graph --> UI
  Graph -->|optional classification| Chat[ChatOpenAI]
  Graph -->|scoped reads| Orders[(vc_orders)]
  Mock[Mock catalog and stock] --> Graph
  Graph <-->|thread UUID| Checkpoints[(LangGraph checkpoints)]
  Graph --> Audit[(vc_decisions and vc_evaluations)]
  Graph --> Policy[Policy subgraph]
  Docs[MD / TXT / PDF / JSON] --> CLI[Ingestion CLI]
  CLI --> Embed[OpenAI or local vectors]
  Embed --> Index[(rag_documents and rag_chunks)]
  CLI --> Runs[(rag_ingestions)]
  Policy -->|query vector| Embed
  Policy <-->|filtered retrieval| Index
  Rules[Reviewed JSON rule manifest] --> Graph
  Rules --> Policy
```

PostgreSQL hosts the application, RAG and checkpoint tables. SQLite provides the same logical separation for local runs. Only the ingestion path writes the policy index. At setup the app seeds missing demo orders. During a Phase 2 turn the graph reads customer facts and writes checkpoints and audits. There is no call to the Phase 1 executor.

## Parent graph

```mermaid
flowchart TD
  A([Start]) --> B[Context resolver]
  B --> C[Supervisor and multi-intent expansion]
  C --> D[Order subgraph]
  C --> E[Policy subgraph per request and item]
  D --> F[Wait for both branches]
  E --> F
  F -->|exchange or damage| G[Inventory]
  F -->|refund| H[Refund calculation]
  F -->|no extra facts| I[Synthesizer]
  G --> I
  H --> I
  I --> J[Deterministic business rules]
  J --> K[Decision router]
  K --> L[Audit and generate response]
  L --> M([End])
```

1. The UI masks recognized personal information before the first checkpoint. The context node checks thread ownership and clears transient branch results. The supervisor splits requests into actions and resolves order numbers and pending details from the same thread.
2. The two branches perform separate customer-scoped reads. The policy branch uses order metadata for category and window selection. The order branch validates quantities, payment totals and dates. A version mismatch at the join prevents recommendations based on inconsistent snapshots.
3. Inventory and refund calculations run only for applicable actions. Both can run in the same step on a multi-intent request. Independent state keys and a timing reducer avoid concurrent writes to the same value.
4. The synthesizer joins evidence, item facts, inventory and estimates. The rule engine applies reviewed terms, caps refundable amounts and checks the aggregate approval limit for each order. The router retains the first clarification for the next turn. Every line receives a decision.
5. A response carries citations and next steps. Decision audits use a correlation UUID and line position. A proposal is a preview and has no authorization semantics. A later execution phase would need fresh identity, price, policy, inventory and version checks.

## Policy subgraph

```mermaid
flowchart TD
  Q[Resolved intent plus follow-up text] --> R[Query rewriter]
  R --> M[Metadata resolver]
  M --> S[Vector cosine similarity]
  M --> K[BM25 keyword search]
  S --> F[Reciprocal rank fusion]
  K --> F
  F --> D[Optional reranking and deduplication]
  D --> V[Evidence validator]
  V --> X[Pydantic evidence extractor]
  X --> Y[Structured clauses or failure status]
```

Metadata filtering selects the latest applicable version by policy ID, category, effective dates, customer region and product scope. The two rankings contribute reciprocal scores of 1 / (60 + rank) for positive matches. Duplicate clause references collapse to their best ranked fragment. Optional reranking puts the primary category first. The top K must include the required clause for every relevant category.

Reviewed IDs, versions, source digests and structured terms must match the manifest. An absent clause produces `INSUFFICIENT_POLICY_EVIDENCE`. An unreviewed version or changed policy produces `POLICY_CONFLICT`. The retrieved text is display data and never enters the chat model's instruction context. Explanations use deterministic templates and reviewed policy text. A handled service failure returns `SYSTEM_ERROR`. If the persistence layer itself is unavailable the app displays a reference and stops the turn.

## Example

For “Refund 1 unit #1001 and exchange it for size L”, the refund branch reads the two-unit purchase. One unit costs $32.00, receives $4.00 of the promotion and $2.24 of tax, yielding $30.24. The exchange branch looks up the blue L variant and its available quantity. Each request receives its own evidence and outcome. They are alternative estimates and do not create a combined transaction.
