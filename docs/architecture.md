# VoxCart architecture

[Scalable SVG](architecture.svg) | [High-resolution PNG](architecture.png) | [Detailed graph diagrams](phase2.md) | [Phase 1 archive](phase1.md)

![VoxCart Phase 2 workflow with parallel order and policy retrieval, hybrid search, optional inventory and refund checks, and item-level recommendations](architecture.svg)

## How to read the diagram

The left panel follows one customer message. The dashed line connects the Policy subgraph to its expanded view on the right. The ingestion CLI builds the policy index before retrieval. The bottom panel shows what persists across conversations.

| Stage | What happens | Implementation |
| --- | --- | --- |
| Chat and routing | Streamlit masks recognized personal details. The supervisor resolves follow-ups and separates intents using local rules or optional OpenAI classification. | [Chat](../app.py), [context](../voxcart/context.py) |
| Parallel retrieval | The Order branch reads customer-scoped facts. The Policy branch filters the index and combines vector and keyword rankings. | [Workflow](../voxcart/workflow.py), [retrieval](../voxcart/retrieval.py) |
| Conditional checks | Exchanges and damage claims need stock information. Refunds need a calculation in integer cents. A cancellation can skip both checks. | [Commerce services](../voxcart/commerce.py) |
| Decision | The synthesizer joins the evidence and facts. Deterministic rules evaluate each item and identify any required review. | [Rules](../config/rules.json), [decisions](../voxcart/decisions.py) |
| Response and storage | The customer sees citations and next steps. LangGraph checkpoints preserve the thread, and the database records the rule outcomes. | [Views](../voxcart/views.py), [schema](../migrations/002_policy.sql) |

## What changed in Phase 2

Phase 1 paused for approval and could apply a simulated order change. Phase 2 stops after the recommendation. For example, a refund above the configured threshold produces a review indicator and an estimate. No approval is collected and no payment is issued.

[Run VoxCart](../README.md) | [Explore the Phase 2 execution diagrams](phase2.md) | [View the original Phase 1 workflow](phase1.md)
