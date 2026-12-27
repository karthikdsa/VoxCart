# VoxCart
Intelligent Returns, Exchanges & Order Management Assistant · Phase 1

A text-only Streamlit demo with a typed LangGraph workflow, durable chat threads and human approval before each simulated order change.

## Architecture

[Detailed architecture and technology stack](docs/architecture.md) · [Scalable SVG](docs/architecture.svg) · [High-resolution PNG](docs/architecture.png)

![VoxCart request routing, parallel order and policy lookups, customer review and persistence](docs/architecture.svg)

## Run locally

Use Python 3.12 and uv. In PowerShell from the project directory run

```powershell
uv sync --locked
uv run streamlit run app.py --server.address 127.0.0.1
```

Open http://127.0.0.1:8501. With no configuration the app uses voxcart.sqlite and local intent rules. The sidebar lists saved threads for the selected demo customer. Reopen a chat after restarting to continue at the last checkpoint, including pending approvals.

## PostgreSQL

For a local Docker Compose database, copy the example only if you have no existing .env file.

```powershell
Copy-Item .env.example .env
docker compose up -d --wait
uv run streamlit run app.py --server.address 127.0.0.1
```

Alternatively set DATABASE_URL to a PostgreSQL connection URI for an existing dedicated database. The database user needs permission to create tables and indexes. Startup initializes PostgresSaver and the order, thread and receipt tables. The Compose volume preserves data across restarts. Backends have separate histories. Switching databases does not migrate data.

## Model routing

Set OPENAI_API_KEY and optionally OPENAI_MODEL in .env and restart. The model receives the latest message and pending action for structured intent and slot extraction. Use fictional data. Missing credentials or a handled model error activates local rules. The UI shows which route ran. Order numbers come from the text or the active thread. Eligibility, response wording and writes are deterministic.

## Try it

Start as Maya Chen. Use separate orders or decline at review to keep trying other scenarios.

| Message | Expected behavior |
| --- | --- |
| Track #1001, then “Exchange it” | Choose L, then review the size exchange |
| Return #1001 | Review a return request |
| Refund #1001 | Review a simulated $32 refund |
| Change address for #1002 | Enter “72 Park Avenue” and review |
| Cancel #1002 | Approve or decline cancellation |
| Cancel #1003 | Already shipped |
| Return #1004 | Outside the 30-day window |
| Track #1005 | Visible only to Jon Bell |

## Execution

The supervisor routes help and general policy questions directly to the synthesizer. For account requests, independent Order and Policy subgraphs run in the same LangGraph step. The synthesizer joins the results, asks for missing details, checks the order against the rule and prepares a proposal. LangGraph interrupt pauses the thread until the customer approves or declines. A matching proposal ID is required to commit. A version check rejects competing updates. The order change and receipt commit together, allowing safe replay after a crash.

Each order has one item. The mock policy allows returns, same-product size exchanges and full refunds through day 30 after delivery. Only processing orders allow address changes or cancellation. Eligibility is evaluated when the proposal is created. Customer selection simulates identity and the customer performs the review. There is no staff authentication, payment processing, shipment integration or voice interface. Use only as a local demo.

## Tests

```powershell
uv run pytest -q
uv run ruff check app.py voxcart tests
```

The default tests use temporary SQLite files. For PostgreSQL, set VOXCART_TEST_URL to a disposable database URI ending in /voxcart_test and run the tests again. The graph fixture resets the orders in that database. Streamlit tests always use SQLite.


