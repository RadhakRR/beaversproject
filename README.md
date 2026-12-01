# Beaver's Choice — five-agent capstone, submission v1.0

This release contains exactly five executable agents: Orchestrator, Inventory &
Supply, Quotation, Sales & Finance, and Customer Communication. The UI/API and text
entry point use that composition. Offline execution uses real smolagents agents,
framework tools, supplied helpers and SQLite operations; tool selection is deterministic.

## Setup and run (Python 3.11 or later)

Extract the ZIP, open PowerShell in this folder, and run:

```powershell
py -3.11 -m venv .venv
./.venv/Scripts/python.exe -m pip install -e ".[dev]"
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
./.venv/Scripts/python.exe scripts/init_fulfillment.py
./.venv/Scripts/python.exe -m uvicorn beavers_choice.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

In a second PowerShell terminal, from this folder:

```powershell
./.venv/Scripts/python.exe -m streamlit run scripts/streamlit_app.py --server.port 8501
```

Open http://127.0.0.1:8501 (UI) or http://127.0.0.1:8000/docs (API documentation).
Keep both terminals open; Ctrl+C stops each service. No API key is required in the
supplied offline configuration. `.env` and credentials are not shipped.

`requirements-dev.lock.txt` records the tested Windows/Python 3.13 dependencies.
The installation command above uses the compatible ranges in `pyproject.toml`.

## Included database

`data/fulfillment/operations.db` is a consistent SQLite snapshot of the current
working fulfillment database, including its existing simulation history. Its
integrity, foreign keys and source/destination table counts were checked.
`scripts/init_fulfillment.py` verifies an existing store; it does not reset or reseed it.
See `SUBMISSION_DATABASE.json` for snapshot details. No other database is included.

For a separate fresh simulation, change `FULFILLMENT_DATABASE_URL` in `.env` to a
new filename, initialize it in Operator view, and restart the API. Do not replace
the included history. Simulation business dates follow the selected store, not the
computer's current date. Use a deadline after the displayed simulation date.

## Customer and operator use

Customer view prepares an informational quote. It preserves requested product
names/qualifiers, quantities/units, prices, discounts, totals and known timing,
with line-specific explanations for unknown products, conversions and deadlines.
Quotes do not accept orders or reserve stock automatically.

Operator view provides explicit local demo roles. Manager approval, customer
acceptance and receipt/advancement are separate confirmed actions. These local
roles are simulation controls, not production authentication. No real payment,
supplier order, email or physical shipment is performed. Exact retries retain
their saved receipts; saved-request reads use the current public renderer.

## Verification

```powershell
./.venv/Scripts/python.exe -m pytest -q
./.venv/Scripts/python.exe scripts/verify_five_agent_workflow.py --report data/generated/five-agent-proof.json
./.venv/Scripts/python.exe scripts/verify_starter_helpers.py --report data/generated/helper-proof.json
./.venv/Scripts/python.exe scripts/verify_fulfillment_workspace.py --report data/generated/http-restart-proof.json
```

Tests use disposable databases and block provider calls. Packaged validation
results are under `validation/`. The supplied starter helper implementation and
its three CSV inputs are preserved under `projectstarter/`; the root
`project_starter.py` is the completed JSON-lines entry point.

## Evaluation and submission limitation

`data/evaluation/official/test_results.csv` covers all 20 unchanged supplied requests.
The measured result is **0 fully fulfilled and 0 cash-changing requests**: the
required minimum of three for each remains **NOT_MET**. There are 17 clarification
outcomes and 3 declines, with reasons and reconciled evidence. Passing software
tests and improved explanations do not establish official dataset compliance.

The separately labeled user-revised input produces 5 full/cash-changing requests.
Rows 10–20 differ from the original; those successes are supplemental evidence.
Both original and revised request/result CSVs are embedded faithfully in slide 8
of `docs/BeaversProjectDoc.pptx`, using macro-free Excel objects with dates preserved
as text. Raw CSV files remain authoritative.

To create another independent original-input run:

```powershell
./.venv/Scripts/python.exe scripts/evaluate_fulfillment.py
```

Exit 2 means completed evidence with unmet numerical criteria; exit 1 means a setup
or export failure. `scripts/evaluate_revised.py` runs only the supplemental input.

See [design](docs/design.md), [reflection](docs/reflection.md),
[documentation index](docs/README.md) and [release validation](validation/release-summary.json).
