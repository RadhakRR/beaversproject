"""Supervised, dated completed sales with atomic ledger effects and owned supply."""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from uuid import uuid4

from beavers_choice.domain.models.helper_operations import HelperBatchRequest
from beavers_choice.domain.models.settlement import (
    Acceptance, AdvanceCommand, AdvanceResult, Approval, CancelPendingCommand, FinancialSnapshot,
    FulfillmentLine, FulfillmentResult, PlanApprovalCommand, SettlementActor, SettlementError,
    SettlementPlan, SettlementPlanLine, StageSettlementCommand, SupplyCommitment, TransactionIntent,
)
from beavers_choice.domain.services.helper_operations import normalize_cutoff
from beavers_choice.domain.services.quotations import POLICY, money, quotation_hash
from beavers_choice.domain.settlement_repository import SettlementRepository


def digest(payload):
    return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()


class SettlementService:
    def __init__(self, repository: SettlementRepository):
        self.repository = repository

    @staticmethod
    def _actor(actor, role):
        if not isinstance(actor,SettlementActor) or not actor.actor.strip() or role not in actor.roles:
            raise SettlementError('SETTLEMENT_ROLE_REQUIRED')

    @staticmethod
    def _fingerprint(kind, command, actor):
        return digest(dict(kind=kind,command=command.model_dump(mode='json'),actor=actor.actor))

    def stage(self, command: StageSettlementCommand) -> SettlementPlan:
        with self.repository.unit_of_work() as session:
            return self._plan(session,command)

    def _plan(self, session, command):
        session.ensure_date(command.business_date)
        assessment = session.quote(command)
        request,quote = assessment.request,assessment.quote
        if command.business_date < request.request_date or command.business_date > quote.valid_until:
            raise SettlementError('QUOTE_EXPIRED_OR_NOT_YET_VALID')
        needed = assessment.inventory.need_by
        if needed is None or command.business_date > needed or assessment.inventory.reasons:
            raise SettlementError('QUOTE_NOT_EXECUTABLE')
        if any(a.startswith(('DEADLINE_','DELIVERY_DATE_REQUIRED','DISCOUNT_CONFLICT','DISCOUNT_REQUIRED','QUOTE_EXPIRED')) for a in quote.assumptions):
            raise SettlementError('QUOTE_NOT_EXECUTABLE')
        all_ids = [line.line_id for line in quote.lines]
        selected = set(command.line_ids or all_ids)
        if not selected or not selected.issubset(all_ids):
            raise SettlementError('INVALID_ACCEPTED_SCOPE')
        full = selected == set(all_ids)
        if not full and (request.fulfillment_policy != 'EXPLICIT_PARTIAL' or command.partial_consent is not True):
            raise SettlementError('PARTIAL_CONSENT_REQUIRED')
        if full and not quote.complete_order_quote:
            raise SettlementError('QUOTE_NOT_EXECUTABLE')
        chosen = [line for line in quote.lines if line.line_id in selected]
        requested_lines = {line.line_id:line for line in assessment.inventory.lines}
        if any(line.status!='QUOTABLE' or line.catalog_item is None or line.quantity is None for line in chosen):
            raise SettlementError('UNQUOTABLE_ACCEPTED_LINE')
        quantities = {}
        for line in chosen:quantities[line.catalog_item] = quantities.get(line.catalog_item,0)+line.quantity
        cutoff = normalize_cutoff(command.business_date.isoformat())
        snapshot = session.snapshot(cutoff,quantities)
        if snapshot['ledger_hash'] != quote.ledger_hash:
            raise SettlementError('QUOTE_EVIDENCE_STALE')
        actual_hash = quotation_hash(request,quote.lines,snapshot['source_hashes'],quote.ledger_hash,
            assessment.inventory.assessed_as_of,quote.valid_until,quote.status,quote.approval_reasons)
        if actual_hash != quote.quote_hash:
            raise SettlementError('QUOTE_CONTENT_INVALID')
        remaining = dict(snapshot['stock'])
        prices = {r['item_name']:Decimal(str(r['unit_price'])) for r in self.repository.catalog}
        required,lines = set(),[]
        for line in chosen:
            item,qty = line.catalog_item,line.quantity
            unit = (prices[item]*Decimal(POLICY['markup'])).quantize(Decimal('0.0001'),rounding=ROUND_HALF_UP)
            eligible = Decimal('0.10') if qty>=1000 else Decimal('0.05') if qty>=500 else Decimal('0.00')
            if unit!=line.unit_price or money(unit*qty*(1-line.discount_rate))!=line.line_total:
                raise SettlementError('QUOTE_PRICE_INVALID')
            if line.line_total<=0:raise SettlementError('ZERO_VALUE_SALE_UNSUPPORTED')
            if line.discount_rate!=eligible:required.add('PRICING_EXCEPTION')
            held = min(remaining[item],qty);remaining[item]-=held;short=qty-held
            arrival = date.fromisoformat(snapshot['arrivals'][item]) if short else command.business_date
            if short:
                required.add('PURCHASE')
                if command.business_date.isoformat()!=assessment.inventory.assessed_as_of[:10]:
                    raise SettlementError('QUOTE_REFRESH_REQUIRED')
            if arrival>needed:raise SettlementError('DELIVERY_DEADLINE_UNFEASIBLE')
            lines.append(SettlementPlanLine(line_id=line.line_id,item_name=item,quantity=qty,
                unit=requested_lines[line.line_id].raw_unit,held_units=held,
                purchase_quantity=short,purchase_cost=money(prices[item]*short),available_date=arrival,
                sale_amount=line.line_total))
        purchase = money(sum((line.purchase_cost for line in lines),Decimal(0)))
        if purchase>Decimal(snapshot['cash']):raise SettlementError('INSUFFICIENT_SPENDABLE_CASH')
        plan = SettlementPlan(run_id=command.run_id,request_id=command.request_id,quote_id=quote.quote_id,
            quote_revision=quote.revision,quote_hash=quote.quote_hash,plan_hash='0'*64,
            evidence_hash=snapshot['ledger_hash'],business_date=command.business_date,
            due_date=max(line.available_date for line in lines),need_by=needed,lines=tuple(lines),
            required_approvals=tuple(sorted(required)),sale_amount=money(sum((line.sale_amount for line in lines),Decimal(0))),
            purchase_cost=purchase,fully_fulfilled_scope=full,remainder_line_ids=tuple(i for i in all_ids if i not in selected))
        return plan.model_copy(update={'plan_hash':digest(plan.model_dump(mode='json',exclude={'plan_hash'}))})

    def approve(self, command: PlanApprovalCommand, actor: SettlementActor) -> Approval:
        self._actor(actor,'manager');kind='FULFILLMENT_APPROVAL';fingerprint=self._fingerprint(kind,command,actor)
        with self.repository.unit_of_work() as session:
            cached=session.receipt(command.action_id,fingerprint,kind)
            if cached:return Approval.model_validate(cached).model_copy(update={'request_replayed':True})
            plan=self._plan(session,command)
            if plan.plan_hash!=command.plan_hash:raise SettlementError('PLAN_HASH_MISMATCH')
            if session.existing(command.run_id,command.request_id):raise SettlementError('ORDER_ALREADY_ACCEPTED')
            if command.scope not in plan.required_approvals:raise SettlementError('APPROVAL_SCOPE_NOT_REQUIRED')
            result=Approval(approval_id='APR-'+uuid4().hex,run_id=plan.run_id,request_id=plan.request_id,
                scope=command.scope,plan_hash=plan.plan_hash,approved=command.approved,actor=actor.actor)
            session.save_approval(result)
            session.event(command.action_id,'APPROVAL_RECORDED',command.business_date,{'approval_id':result.approval_id,'approved':result.approved})
            session.save_receipt(command.action_id,fingerprint,kind,result)
            return result

    def accept(self, command: Acceptance, actor: SettlementActor) -> FulfillmentResult:
        self._actor(actor,'sales_operator');kind='FULFILLMENT_ACCEPT';fingerprint=self._fingerprint(kind,command,actor)
        with self.repository.unit_of_work() as session:
            cached=session.receipt(command.action_id,fingerprint,kind)
            if cached:return FulfillmentResult.model_validate(cached).model_copy(update={'request_replayed':True})
            if session.existing(command.run_id,command.request_id):raise SettlementError('ORDER_ALREADY_ACCEPTED')
            plan=self._plan(session,command)
            if plan.plan_hash!=command.plan_hash:raise SettlementError('PLAN_HASH_MISMATCH')
            for scope in plan.required_approvals:
                approval=session.latest_approval(plan,scope)
                if approval is None or not approval.approved:raise SettlementError('PLAN_APPROVAL_REQUIRED')
            if plan.purchase_cost > 0 and plan.due_date == command.business_date:
                self._actor(actor,'warehouse_operator')
            cash=session.financial(normalize_cutoff(command.business_date.isoformat())).cash_balance
            order_id='ORD-'+uuid4().hex
            supply_approval=session.latest_approval(plan,'PURCHASE') if plan.purchase_cost else None
            commitments=tuple(SupplyCommitment(commitment_id=order_id+':'+line.line_id,
                request_id=plan.request_id,order_id=order_id,line_id=line.line_id,catalog_item=line.item_name,
                purchase_quantity=line.purchase_quantity,encumbered_cost=line.purchase_cost,
                available_at=normalize_cutoff(line.available_date.isoformat())+'Z',scheduled_receipt_date=plan.due_date,
                need_by=plan.need_by,status='PENDING',plan_hash=plan.plan_hash,approval_id=supply_approval.approval_id)
                for line in plan.lines if line.purchase_quantity)
            result=FulfillmentResult(order_id=order_id,run_id=plan.run_id,request_id=plan.request_id,
                version=1,status='AWAITING_SUPPLY' if plan.due_date>command.business_date else 'READY_TO_SETTLE',
                plan=plan,handling_cash_before=cash,handling_cash_after=cash,
                supply_commitments=commitments,
                customer_message=f'SIMULATION ONLY. Accepted total {plan.sale_amount} simulated dollars for '+
                    '; '.join(f'{line.quantity} {line.unit} of {line.item_name}' for line in plan.lines)+
                    f'. Planned consolidated availability {plan.due_date}; awaiting the approved supply event. No sale has settled or physical delivery been confirmed.')
            session.create_order(result)
            session.event(command.action_id,'ORDER_ACCEPTED',command.business_date,{'order_id':result.order_id,'status':result.status})
            if result.status=='READY_TO_SETTLE':result=self._settle(session,result,command.action_id)
            session.advance_clock(command.business_date)
            session.save_receipt(command.action_id,fingerprint,kind,result)
            return result

    def _settle(self, session, order, action_id):
        if order.status not in ('AWAITING_SUPPLY','READY_TO_SETTLE'):raise SettlementError('ORDER_STATE_INVALID')
        session.validate_ownership(order)
        plan=order.plan
        if digest(plan.model_dump(mode='json',exclude={'plan_hash'}))!=plan.plan_hash:
            raise SettlementError('ACCEPTED_PLAN_INVALID')
        if plan.due_date>plan.need_by:raise SettlementError('DELIVERY_DEADLINE_UNFEASIBLE')
        intents=[]
        for line in plan.lines:
            if line.purchase_quantity:
                intents.append(TransactionIntent(action_id=action_id,request_id=plan.request_id,order_id=order.order_id,
                    line_id=line.line_id,type='stock_orders',item=line.item_name,quantity=line.purchase_quantity,
                    amount=line.purchase_cost,effective_at=normalize_cutoff(plan.due_date.isoformat())+'Z'))
            intents.append(TransactionIntent(action_id=action_id,request_id=plan.request_id,order_id=order.order_id,
                line_id=line.line_id,type='sales',item=line.item_name,quantity=line.quantity,
                amount=line.sale_amount,effective_at=normalize_cutoff(plan.due_date.isoformat())+'Z'))
        batch=HelperBatchRequest.model_validate(dict(action_id='F6-'+order.order_id,effective_date=plan.due_date.isoformat(),
            lines=[dict(item_name=i.item,transaction_type=i.type,quantity=i.quantity,price=str(i.amount)) for i in intents]))
        posted=session.post(batch,normalize_cutoff(plan.due_date.isoformat()),order.order_id)
        ordered=sorted(intents,key=lambda intent:intent.type!='stock_orders')
        by_line={line.line_id:[] for line in plan.lines}
        for intent,identifier in zip(ordered,posted['transaction_ids']):by_line[intent.line_id].append(identifier)
        lines=tuple(FulfillmentLine(line_id=line.line_id,catalog_item=line.item_name,quantity=line.quantity,unit=line.unit,
            transaction_ids=tuple(by_line[line.line_id]),sale_amount=line.sale_amount,
            settled_at=normalize_cutoff(plan.due_date.isoformat())+'Z') for line in plan.lines)
        status='COMPLETED_SIMULATED' if plan.fully_fulfilled_scope else 'PARTIAL_SIMULATED'
        text=f'SIMULATION ONLY. {status}: accepted sale total {plan.sale_amount} simulated dollars. '
        text+='; '.join(f'{line.quantity} {line.unit} of {line.item_name}' for line in plan.lines)
        if plan.remainder_line_ids:text+='; remaining lines not fulfilled: '+', '.join(plan.remainder_line_ids)
        text+='. No physical shipment or real payment is claimed.'
        result=order.model_copy(update=dict(version=order.version+1,status=status,lines=lines,
            transaction_ids=tuple(posted['transaction_ids']),sale_amount=plan.sale_amount,purchase_amount=plan.purchase_cost,
            handling_cash_after=Decimal(posted['cash_after']) if plan.due_date==plan.business_date else order.handling_cash_after,
            settlement_cash_before=Decimal(posted['cash_before']),settlement_cash_after=Decimal(posted['cash_after']),
            attributable_cash_delta=Decimal(posted['cash_delta']),customer_message=text))
        result=result.model_copy(update={'supply_commitments':tuple(c.model_copy(update={'status':'RECEIVED_SIMULATED'})
                                                                    for c in result.supply_commitments)})
        session.update_order(result,order.version)
        session.event(action_id,'ORDER_SETTLED',plan.due_date,{'order_id':order.order_id,'transaction_ids':posted['transaction_ids']})
        return result

    def advance(self, command: AdvanceCommand, actor: SettlementActor) -> AdvanceResult:
        self._actor(actor,'sales_operator');kind='FULFILLMENT_ADVANCE';fingerprint=self._fingerprint(kind,command,actor)
        with self.repository.unit_of_work() as session:
            cached=session.receipt(command.action_id,fingerprint,kind)
            if cached:return AdvanceResult.model_validate(cached).model_copy(update={'request_replayed':True})
            session.ensure_date(command.business_date,allow_due=True)
            due=session.due_orders(command.business_date)
            if any(order.plan.purchase_cost>0 for order in due):self._actor(actor,'warehouse_operator')
            settled=tuple(self._settle(session,order,command.action_id) for order in due)
            session.advance_clock(command.business_date)
            session.event(command.action_id,'CLOCK_ADVANCED',command.business_date,{'settled_orders':[o.order_id for o in settled]})
            result=AdvanceResult(business_date=command.business_date,settled_orders=settled,
                financial=session.financial(normalize_cutoff(command.business_date.isoformat())))
            session.save_receipt(command.action_id,fingerprint,kind,result)
            return result

    def cancel(self, command: CancelPendingCommand, actor: SettlementActor, *, run_id: str, request_id: str) -> FulfillmentResult:
        self._actor(actor,'sales_operator');kind='FULFILLMENT_CANCEL'
        fingerprint=digest(dict(command=command.model_dump(mode='json'),actor=actor.actor,run_id=run_id,request_id=request_id))
        with self.repository.unit_of_work() as session:
            cached=session.receipt(command.action_id,fingerprint,kind)
            if cached:return FulfillmentResult.model_validate(cached).model_copy(update={'request_replayed':True})
            order=session.order(command.order_id,run_id=run_id,request_id=request_id)
            if order.version!=command.expected_version:raise SettlementError('ORDER_VERSION_CONFLICT')
            if order.status!='AWAITING_SUPPLY':raise SettlementError('POST_SETTLEMENT_CANCELLATION_UNSUPPORTED')
            session.ensure_date(command.business_date)
            if command.business_date>=order.plan.due_date:raise SettlementError('CANCELLATION_TOO_LATE')
            session.validate_ownership(order)
            result=order.model_copy(update=dict(version=order.version+1,status='CANCELLED',
                supply_commitments=tuple(c.model_copy(update={'status':'CANCELLED'}) for c in order.supply_commitments),
                customer_message='SIMULATION ONLY. Pending order cancelled; its stock holds and cash commitments released. No sale or refund was posted.'))
            session.update_order(result,order.version)
            session.advance_clock(command.business_date)
            session.event(command.action_id,'ORDER_CANCELLED',command.business_date,{'order_id':order.order_id})
            session.save_receipt(command.action_id,fingerprint,kind,result)
            return result

    def get_order(self, order_id: str, *, run_id: str, request_id: str) -> FulfillmentResult:
        with self.repository.unit_of_work() as session:return session.order(order_id,run_id=run_id,request_id=request_id)

    def financial(self) -> FinancialSnapshot:
        with self.repository.unit_of_work() as session:
            today=date.fromisoformat(session.clock())
            return session.financial(normalize_cutoff(today.isoformat()))
