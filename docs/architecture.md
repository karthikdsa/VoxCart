# VoxCart architecture

## Phases 1 through 3 | Agents, policy retrieval and approvals

![VoxCart Phases 1 through 3 showing the Supervisor, Order, Policy, Inventory, Refund Estimation and Synthesizer agents, policy retrieval, human approvals and controlled execution](architecture.svg)

[Scalable SVG](architecture.svg) | [High-resolution PNG](architecture.png) | [Detailed workflow and sequence](phase3.md#architecture)

Start at the **Supervisor agent** in the upper left. It routes requests to the Order and Policy subgraphs in parallel. The upper right expands the Policy subgraph into vector search, BM25, rank fusion and evidence validation. The dispatcher selects the Inventory agent, Refund Estimation agent, both or neither. The Synthesizer combines the results before the business rules evaluate each item.

Follow the proposals down to the **Phase 3 approval workflow**. The customer confirms the terms, and staff review follows when required. Both paths reach the executor on the right. The bottom panels show how decisions, checkpoints and receipts survive a restart.

For example, a customer can exchange jeans and request a late jacket return in one message. Each item gets a separate workflow, so the exchange can finish while the return waits for a manager.

| Stage | Responsibility | Implementation |
| --- | --- | --- |
| Assess the request | Combine customer-scoped order facts with retrieved policy evidence. Apply eligibility rules and create an independent workflow for each actionable line. | [Parent graph](../voxcart/workflow.py), [approval rules](../voxcart/approval.py) |
| Collect authorization | Pause for customer confirmation. When staff review is required, verify the role and decision version. Modified terms require new confirmation. | [Action graph](../voxcart/hitl.py), [review commands](../voxcart/review.py) |
| Apply the decision | Recheck the current order, policy, stock and payment balance. Record the mock operation and receipt together. | [Executor](../voxcart/executor.py) |
| Recover and notify | Resume pending work from durable signals and checkpoints. Preserve status history, notification records and audit events. | [Ledger](../voxcart/ledger.py), [schema](../migrations/003_approvals.sql) |

## Phase 2 architecture

[Scalable SVG](phase2.svg) | [High-resolution PNG](phase2.png) | [Detailed graph diagrams](phase2.md) | [Phase 1 archive](phase1.md)

![VoxCart Phase 2 workflow with parallel order and policy retrieval, hybrid search, optional inventory and refund checks, and item-level recommendations](phase2.svg)

### How to read the Phase 2 diagram

The left panel follows one customer message. The dashed line connects the Policy subgraph to its expanded view on the right. The ingestion CLI builds the policy index before retrieval. The bottom panel shows what persists across conversations.

| Stage | What happens | Implementation |
| --- | --- | --- |
| Chat and routing | Streamlit masks recognized personal details. The supervisor resolves follow-ups and separates intents using local rules or optional OpenAI classification. | [Chat](../app.py), [context](../voxcart/context.py) |
| Parallel retrieval | The Order branch reads customer-scoped facts. The Policy branch filters the index and combines vector and keyword rankings. | [Workflow](../voxcart/workflow.py), [retrieval](../voxcart/retrieval.py) |
| Conditional checks | Exchanges and damage claims need stock information. Refunds need a calculation in integer cents. A cancellation can skip both checks. | [Commerce services](../voxcart/commerce.py) |
| Decision | The synthesizer joins the evidence and facts. Deterministic rules evaluate each item and identify any required review. | [Rules](../config/rules.json), [decisions](../voxcart/decisions.py) |
| Response and storage | The customer sees citations and next steps. LangGraph checkpoints preserve the thread, and the database records the rule outcomes. | [Views](../voxcart/views.py), [schema](../migrations/002_policy.sql) |

### What changed in Phase 2

Phase 1 paused for approval and could apply a simulated order change. Phase 2 stops after the recommendation. For example, a refund above the configured threshold produces a review indicator and an estimate. No approval is collected and no payment is issued.

[Run VoxCart](../README.md) | [Explore the Phase 2 execution diagrams](phase2.md) | [View the original Phase 1 workflow](phase1.md)
