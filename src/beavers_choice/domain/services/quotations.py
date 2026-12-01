"""Deterministic multi-item supply and proposed educational quotation policy."""

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import re
from uuid import uuid4

from beavers_choice.domain.models.quotations import (
    InventoryDecision, InventoryPlan, Quote, QuotationAssessment, QuotationError, QuotationLine, SalesRequest,
)
from beavers_choice.domain.quotation_repository import QuotationRepository
from beavers_choice.domain.services.helper_operations import normalize_cutoff
from beavers_choice.domain.services.request_lines import deadlines, extract_lines

CENT = Decimal("0.01")
POLICY = {"version": "PRICING-V1-PROPOSED", "markup": "1.25",
          "discounts": [[0, "0.00"], [500, "0.05"], [1000, "0.10"]],
          "validity_days": 14, "rounding": "ROUND_HALF_UP"}


def money(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def quotation_hash(request, lines, source_hashes, ledger_hash, assessed_as_of,
                   valid_until, status, approvals):
    canonical = {"request": request.model_dump(mode="json"), "policy": POLICY,
        "source_hashes": source_hashes, "ledger_hash": ledger_hash,
        "assessed_as_of": assessed_as_of, "valid_until": valid_until.isoformat(),
        "lines": [line.model_dump(mode="json", exclude={"reason"}) for line in lines], "status": status,
        "approval_reasons": [reason.split(":", 1)[0] for reason in approvals],
        "fulfillment_policy": request.fulfillment_policy}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class InventorySupplyService:
    """Read-only plan with shared stock allocation and aggregate purchase feasibility."""

    def __init__(self, repository: QuotationRepository):
        self.repository = repository

    def assess(self, request: SalesRequest, *, as_of: date | None = None):
        with self.repository.unit_of_work() as session:
            return self.prepare(request, session, as_of=as_of)[0]

    def prepare(self, request, session, *, as_of=None):
        catalog = self.repository.catalog
        lines = extract_lines(request.text, catalog)
        parsed_dates = deadlines(request.text)
        reasons = []
        if len(parsed_dates) > 1 or (request.need_by and parsed_dates and request.need_by not in parsed_dates):
            reasons.append("DEADLINE_CONFLICT: clarify the required delivery date.")
        needed = request.need_by or (next(iter(parsed_dates)) if len(parsed_dates) == 1 else None)
        assessed = as_of or request.request_date
        if type(assessed) is not date or assessed < request.request_date:
            raise QuotationError("INVALID_ASSESSMENT_DATE")
        if needed is None:
            reasons.append("DELIVERY_DATE_REQUIRED: prices are informational until a deadline is provided.")
        quantities = {}
        for line in lines:
            if line.resolution == "RESOLVED":
                quantities[line.catalog_item] = quantities.get(line.catalog_item, 0) + line.quantity_in_units
        snapshot = session.snapshot(normalize_cutoff(assessed.isoformat()), quantities)
        if assessed.isoformat() < snapshot.get("business_date", "2025-01-01"):
            raise QuotationError("ASSESSMENT_BEFORE_BUSINESS_CLOCK")
        prices = {r["item_name"]: Decimal(str(r["unit_price"])) for r in catalog}
        purchase_cost = money(sum((max(q - snapshot["stock"][item], 0) * prices[item]
                                   for item, q in quantities.items()), Decimal(0)))
        affordable = purchase_cost <= Decimal(snapshot["cash"])
        remaining = dict(snapshot["stock"])
        decisions = []
        for line in lines:
            common = dict(line_id=line.line_id, catalog_item=line.catalog_item)
            if line.resolution != "RESOLVED":
                decisions.append(InventoryDecision(**common, stock_as_of=None, spendable_stock=None, shortage=None,
                    supplier_eta=None, outcome="DECLINED" if line.resolution == "UNSUPPORTED" else "NEEDS_CLARIFICATION",
                    reason=line.evidence))
                continue
            item, quantity = line.catalog_item, line.quantity_in_units
            spendable = remaining[item]
            shortage = max(quantity - spendable, 0)
            remaining[item] = max(spendable - quantity, 0)
            arrival = date.fromisoformat(snapshot["arrivals"][item])
            outcome = "REPLENISHMENT_REQUIRED" if shortage else "AVAILABLE"
            reason = "Available at assessment time; this plan does not reserve stock."
            if shortage:
                reason = f"Shortfall {shortage}; supplier estimate {arrival}. Separate purchase approval and receipt are required."
            if needed and (assessed > needed or (shortage and arrival > needed)):
                outcome, reason = "DECLINED", "Required delivery deadline cannot be met under the supplied availability estimate."
            elif shortage and not affordable:
                outcome, reason = "DECLINED", "Replenishment cannot be authorized under current purchasing constraints."
            decisions.append(InventoryDecision(**common, stock_as_of=snapshot.get("physical_stock", snapshot["stock"]).get(item, 0),
                held_units=snapshot.get("held", {}).get(item, 0), spendable_stock=spendable,
                shortage=shortage, supplier_eta=arrival if shortage else None, outcome=outcome, reason=reason))
        return InventoryPlan(request_id=request.request_id, lines=lines,
            ledger_version=snapshot["ledger_version"], ledger_hash=snapshot["ledger_hash"],
            assessed_as_of=assessed.isoformat()+"T23:59:59.999999Z", need_by=needed,
            decisions=tuple(decisions), purchase_cost=purchase_cost, reasons=tuple(reasons)), snapshot


class QuotationService:
    def __init__(self, repository: QuotationRepository):
        self.repository = repository
        self.inventory = InventorySupplyService(repository)

    def calculate(self, request: SalesRequest, *, refresh: bool = False,
                  expected_revision: int | None = None, as_of: date | None = None) -> QuotationAssessment:
        if type(refresh) is not bool or (expected_revision is not None and
                (type(expected_revision) is not int or expected_revision < 1)):
            raise QuotationError("INVALID_REVISION_COMMAND")
        if as_of is not None and (type(as_of) is not date or as_of < request.request_date):
            raise QuotationError("INVALID_ASSESSMENT_DATE")
        if expected_revision is not None and not refresh:
            raise QuotationError("INVALID_REVISION_COMMAND")
        with self.repository.unit_of_work() as session:
            prior = session.latest(request)
            if prior and refresh and session.has_order(request):
                raise QuotationError("REQUEST_ALREADY_ACCEPTED")
            if prior and not refresh:
                current = session.snapshot(normalize_cutoff((as_of or request.request_date).isoformat()), {})
                fresh = (current["ledger_hash"] == prior.quote.ledger_hash and
                         (as_of or request.request_date) <= prior.quote.valid_until and
                         (as_of or request.request_date).isoformat() >= current.get("business_date", "2025-01-01"))
                message = prior.customer_message if fresh else (
                    "STORED QUOTATION: evidence is stale or expired. Refresh explicitly before relying on these terms.\n" + prior.customer_message)
                return prior.model_copy(update={"request_replayed": True, "evidence_current": fresh,
                                                "customer_message": message})
            if refresh and (prior is None or expected_revision != prior.quote.revision):
                raise QuotationError("QUOTE_VERSION_CONFLICT")
            plan, snapshot = self.inventory.prepare(request, session, as_of=as_of)
            catalog = {row["item_name"]: row for row in self.repository.catalog}
            discount_matches = re.findall(r"(?<![\w.])(-?\d+(?:\.\d+)?)\s*(?:%|percent)\s*(?:discount|off)", request.text, re.I)
            requested = request.requested_discount_rate
            parsed = {Decimal(value)/100 for value in discount_matches}
            extra_reasons = list(plan.reasons)
            if len(parsed) > 1 or any(value < 0 or value >= 1 or value.as_tuple().exponent < -4 for value in parsed) or (requested is not None and parsed and requested not in parsed):
                extra_reasons.append("DISCOUNT_CONFLICT: clarify the requested discount.")
            elif requested is None and parsed:
                requested = next(iter(parsed))
            elif requested is None and "discount" in request.text.lower():
                extra_reasons.append("DISCOUNT_REQUIRED: clarify the requested discount rate.")
            quote_lines, approvals = [], []
            for line, decision in zip(plan.lines, plan.decisions):
                if line.resolution != "RESOLVED" or decision.outcome == "DECLINED":
                    status = "UNSUPPORTED" if line.resolution == "UNSUPPORTED" else (
                        "DECLINED" if decision.outcome == "DECLINED" else "NEEDS_CLARIFICATION")
                    quote_lines.append(QuotationLine(line_id=line.line_id, catalog_item=line.catalog_item,
                        quantity=line.quantity_in_units, unit_price=None, discount_rate=None, line_total=None,
                        status=status, reason=decision.reason))
                    continue
                qty = line.quantity_in_units
                eligible = Decimal("0.10") if qty >= 1000 else Decimal("0.05") if qty >= 500 else Decimal("0.00")
                rate = requested if requested is not None and requested < 1 else eligible
                if rate != eligible:
                    approvals.append("DISCOUNT_EXCEPTION: separate manager approval is required.")
                if decision.outcome == "REPLENISHMENT_REQUIRED":
                    approvals.append("SUPPLY_APPROVAL: separate purchase approval and receipt are required.")
                unit = (Decimal(str(catalog[line.catalog_item]["unit_price"])) * Decimal(POLICY["markup"])).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_UP)
                quote_lines.append(QuotationLine(line_id=line.line_id, catalog_item=line.catalog_item, quantity=qty,
                    unit_price=unit, discount_rate=rate, line_total=money(unit*qty*(1-rate)), status="QUOTABLE",
                    reason=f"Discount {rate*100}% applied once; eligible quantity-tier discount {eligible*100}%. No stacking."))
            approvals = tuple(dict.fromkeys(approvals))
            complete = all(line.status == "QUOTABLE" for line in quote_lines) and not extra_reasons
            status = "QUOTED" if complete else "DECLINED"
            if not complete and (extra_reasons or any(line.status == "NEEDS_CLARIFICATION" for line in quote_lines)):
                status = "NEEDS_CLARIFICATION"
            if complete and approvals:
                status = "AWAITING_APPROVAL"
            assessed = as_of or request.request_date
            valid_until = min(request.request_date + timedelta(days=POLICY["validity_days"]),
                              plan.need_by or date.max)
            if assessed > valid_until:
                status, complete = "DECLINED", False
                extra_reasons.append("QUOTE_EXPIRED: request a new dated quotation.")
            assumptions = ("Student-defined PRICING-V1-PROPOSED; not a supplied commercial price policy.",
                "No stock reservation, purchase, payment or customer acceptance is performed.",
                "Supplier dates are simulated availability estimates, not physical delivery guarantees.",
                "Freight, taxes, duties and FX are excluded; denomination is simulated dollars.",
                "Any priced subtotal on an incomplete request is not a full-order offer.") + tuple(extra_reasons)
            quote_id = prior.quote.quote_id if prior else "QUO-"+uuid4().hex
            revision = prior.quote.revision+1 if prior else 1
            history = session.history([line.catalog_item for line in plan.lines if line.resolution == "RESOLVED"])
            quote_hash = quotation_hash(request,quote_lines,snapshot["source_hashes"],snapshot["ledger_hash"],
                                        plan.assessed_as_of,valid_until,status,approvals)
            quote = Quote(quote_id=quote_id, request_id=request.request_id, revision=revision,
                ledger_version=plan.ledger_version, ledger_hash=plan.ledger_hash, valid_until=valid_until,
                lines=tuple(quote_lines), total=money(sum((line.line_total or Decimal(0) for line in quote_lines), Decimal(0))),
                assumptions=assumptions, quote_hash=quote_hash, status=status, complete_order_quote=complete,
                approval_reasons=approvals, historical_context=history)
            assessment = QuotationAssessment(request=request, inventory=plan, quote=quote,
                                             customer_message=self._public_message(plan, quote))
            session.save(assessment)
            return assessment

    @staticmethod
    def _public_message(plan, quote):
        lines = [f"SIMULATION ONLY. Request {quote.request_id}: {quote.status}. Assessment as of {plan.assessed_as_of[:10]}."]
        for source, priced, decision in zip(plan.lines, quote.lines, plan.decisions):
            item = source.raw_description
            quantity = str(source.requested_quantity) if source.requested_quantity is not None else "quantity required"
            text = f"{source.line_id}: {quantity} {source.raw_unit} {item}. "
            if priced.line_total is not None:
                text += f"Unit price {priced.unit_price} simulated dollars; {priced.reason} Line total {priced.line_total}. "
            text += decision.reason
            lines.append(text)
        if quote.complete_order_quote:
            lines.append(f"Total {quote.total} simulated dollars; valid through {quote.valid_until} end of day.")
        else:
            lines.append("No complete-order offer is available. Priced lines are informational; no partial order is accepted automatically.")
        lines.extend(quote.approval_reasons)
        lines.extend(reason for reason in quote.assumptions if reason.startswith(("DELIVERY_", "DEADLINE_", "DISCOUNT_", "QUOTE_EXPIRED")))
        lines.append("No stock reserved or sale completed. Freight/taxes/duties excluded; no real payment or physical delivery is confirmed.")
        return "\n".join(lines)
