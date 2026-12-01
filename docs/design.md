# Five-agent workflow and implementation

The implementation has exactly five smolagents ToolCallingAgent wrappers.
The coordinator, tools, services, repositories and database are supporting code.

| Agent | Responsibility | Boundary |
|---|---|---|
| Orchestrator | Bounded delegation and exact JSON validation | No line extraction, self-approval or direct purchase/sale posting |
| Inventory & Supply | Extract/resolve lines; assess dated stock, shortages and supplier feasibility | Read-only inventory/supply evidence |
| Quotation | Quote history, Decimal pricing/discounts, immutable quote versions | No order acceptance or ledger settlement |
| Sales & Finance | Stage, validate external decisions, settle, advance supply, cancel and reconcile | Sole agent owner of authorized purchase/sale posting |
| Customer Communication | Return allowlisted customer facts and explanations | No database/helper tool or internal cash/cost/history disclosure |

QUOTE delegates inventory -> quotation -> finance staging -> communication.
Other commands delegate finance -> communication; all five engines remain composed.
BoundWorkflowTool exposes no model-supplied arguments. The application binds the
request, dates, exact quote/plan and separate actor authority. JSON observations
are validated against the final answer; skipped/reordered tools, extra arguments
and modified facts fail closed.

All seven supplied helpers execute through real framework tools and the adapter:
get_all_inventory, get_stock_level, get_supplier_delivery_date, search_quote_history,
get_cash_balance, create_transaction and generate_financial_report. Shared reads
revalidate evidence rather than transfer ownership. Conditional helper chains,
tool purposes and bound inputs/outputs are in [the complete diagram](diagrams/compliance.svg)
and [mapping CSV](tool-helper-mapping.csv). There are 19 custom tool names across commands.

The student-defined PRICING-V1-PROPOSED policy uses base price x 1.25, quantity
discounts of 0%, 5% or 10%, and Decimal half-up rounding. Freight, taxes, duties
and FX are excluded. Unknown qualifiers or units are not silently resolved.
ALL_OR_NOTHING is the default; explicit partial scope does not count as full fulfillment.

Manager approval and customer acceptance are separate exact-plan confirmations.
Pending supply is not present stock or a settled sale. Authorized advancement
processes due receipts chronologically. Actual ledger rows, orders and action
receipts commit atomically. Exact retries cannot duplicate cash/stock effects.
COMPLETED_SIMULATED means verified local ledger settlement, not physical delivery.

Presentation calls typed HTTP clients; the API calls the workflow; tools call
domain services and repositories. SQL stays in persistence. Settings and typed
models validate inputs. The release removes unrelated legacy client/model-factory
branches; remaining shared records/interfaces are imported by the current flow or
its tests and do not create additional agents.

PublicLine preserves a bounded requested descriptor and only identifies a canonical
catalog item when resolution is verified. It includes an explanation and safe
reason codes. Known late supplier dates are compared with requested deadlines.
Templates never copy raw internal reasons, errors or historical customer text.
Old recorded receipts remain immutable; current saved-request views are re-rendered.
