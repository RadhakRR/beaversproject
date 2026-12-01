# Reflection: five-agent capstone submission

## Architectural choices

The Orchestrator manages four specialists: Inventory & Supply, Quotation, Sales &
Finance, and Customer Communication. A quote follows that sequence, with validated
JSON text returned through the orchestrator. Operational commands use only Finance
and Communication when inventory/quotation work is unnecessary. These are actual
smolagents agents, including in offline execution, not diagram labels on a larger
worker system. The diagram and tool map accompany this text explanation.

Inventory/sourcing/delivery feasibility were consolidated into one specialist and
sales/accounting into another to satisfy the five-agent limit while retaining
separate domain services. Deterministic Decimal math and typed records keep prices,
stock and dates outside model invention. External manager, sales and warehouse
confirmations retain authority. Atomic receipts and scoped orders provide replay
and recovery. The helper adapter calls the original supplied functions on a shared
connection. Public rendering receives validated customer facts, not internal
financial or historical customer data.

## Evaluation results and strengths

The [official test_results.csv](../data/evaluation/official/test_results.csv)
contains all 20 unchanged supplied requests and 60 parsed requested lines.
Results are 17 NEEDS_CLARIFICATION and 3 DECLINED, with zero execution errors,
zero fully fulfilled requests and zero transaction-supported cash-changing requests.
Cash remains 45059.70 simulated dollars. This fails the minimum of three completed
and three cash-changing requests. Source, ledger and financial evidence reconcile;
correct evidence handling is a strength but cannot turn these business results into a pass.

The main limitation is unresolved product/attribute/unit evidence under conservative
matching and ALL_OR_NOTHING. Row 12 resolves two of three lines but cannot accept
only those lines as a full order. Row 13 resolves both products but needs 500 A4
sheets against 272 initially available; the 228-sheet shortage arrives April 12
after the April 10 deadline. Declining is defensible. Stock, deadlines and source
requests were not rewritten to force success.

The [user-revised dataset](../data/evaluation/user-revised/test_results.csv)
produces five full/cash-changing completions, nine clarifications and six declines.
Its rows 10–20 differ from the original, and its completed rows 16–20 are changed
requests. It proves implementation capability on different inputs, not compliance
on the supplied original. Scripted simulation approvals are explicitly disclosed
in each run's decisions/manifest; they are not real customer or assessor approval.

Strengths include complete row/line retention, honest refusal of unsupported facts,
immutable quotations, real helper/ledger effects, dated supply handling, financial
reconciliation and duplicate-free replay. Current release validation exercises
240 tests plus real-process HTTP/restart and five-agent/helper proofs; it does not
borrow historical full-repository test counts or additional API profiles.

Customer-output remediation preserves requested names/qualifiers and explains
product/unit clarification and supplier date versus deadline. Discount tier and
exception rationale remain visible. Private history, costs, cash and raw errors
remain excluded from dedicated customer responses; synthetic canaries and UI/API
checks cover these boundaries. Local role headers remain educational simulation
controls, not production authentication.

## Further improvements

1. Govern catalog attributes, reviewed aliases and unit conversions with genuine
   product/customer evidence. Implement only supported mappings and rerun the
   unchanged 20-row original dataset in a new store; retain failed prior evidence.
2. If the evaluation protocol permits it, add a supervised clarification round with
   real answer provenance, refreshed quotes and separate acceptance. Never have
   the evaluator invent customer answers.
3. Evaluate live-provider behavior on held-out reviewed requests if required,
   measuring extraction fidelity, unsafe calls, recovery, latency and cost while
   keeping offline CI unpaid and separately labeling mode/model.
4. For a future production system, add authenticated tenant/role boundaries,
   governed secrets/retention and real payment/carrier adapters with idempotency.

These improvements address real limitations; adding agents or weakening checks
would not supply missing product facts. Current offline proofs do not measure live
model quality or physical fulfillment. The submission remains numerically NOT_MET
on the original dataset despite passing software checks and corrected explanations.
