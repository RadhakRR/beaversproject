"""Real quote-to-ledger settlement, custody, clocks, authorization and crash gaps."""

import contextlib
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

import pytest
from pydantic import ValidationError

from beavers_choice.domain.models.helper_operations import ConfirmedHelperAction, HelperBatchRequest, HelperError
from beavers_choice.domain.models.quotations import QuotationError, SalesRequest
from beavers_choice.domain.models.settlement import (
    Acceptance, AdvanceCommand, CancelPendingCommand, PlanApprovalCommand,
    SettlementActor, SettlementError, StageSettlementCommand,
)
from beavers_choice.domain.services.helper_operations import HelperService
from beavers_choice.domain.services.quotations import QuotationService
from beavers_choice.domain.services.settlement import SettlementService
from beavers_choice.persistence.initialization import initialize_store
from beavers_choice.persistence.repositories.helper_operations import SqlAlchemyHelperRepository
from beavers_choice.persistence.repositories.quotations import SqlAlchemyQuotationRepository
from beavers_choice.persistence.repositories.settlement import SqlAlchemySettlementRepository
from beavers_choice.tools.settlement import CommitAcceptedQuoteTool, SettlementToolContext, StageSettlementTool

ACTOR=SettlementActor('synthetic-operator',('manager','sales_operator','warehouse_operator'))


@pytest.fixture(scope='module')
def template(tmp_path_factory):
    p=tmp_path_factory.mktemp('settlement-baseline')/'operations.db'
    initialize_store(p)
    return p


@pytest.fixture
def backend(template,tmp_path):
    p=tmp_path/'operations.db';shutil.copy2(template,p)
    h=SqlAlchemyHelperRepository(p);q=SqlAlchemyQuotationRepository(h);r=SqlAlchemySettlementRepository(q)
    yield p,h,q,r,QuotationService(q),SettlementService(r)
    h.close()


def quote(backend,quantity=100,index=1,text=None,partial=False):
    _,_,_,_,qs,_=backend
    req=SalesRequest(run_id='TEST',request_id=f'REQ-{index}',source_row=index,source_sha256='0'*64,
        text=text or f'Please quote {quantity} sheets of A4 paper by April 15, 2025.',
        request_date='2025-04-01',fulfillment_policy='EXPLICIT_PARTIAL' if partial else 'ALL_OR_NOTHING')
    result=qs.calculate(req)
    command=StageSettlementCommand(run_id=req.run_id,request_id=req.request_id,
        quote_id=result.quote.quote_id,quote_revision=result.quote.revision,quote_hash=result.quote.quote_hash,
        business_date='2025-04-01')
    return req,result,command


def approve(service,command,plan,prefix='APP'):
    for scope in plan.required_approvals:
        service.approve(PlanApprovalCommand(**command.model_dump(),action_id=prefix+'-'+scope,
            plan_hash=plan.plan_hash,confirmation=True,scope=scope,approved=True),ACTOR)


def accept(service,command,plan,action='ACCEPT'):
    return service.accept(Acceptance(**command.model_dump(),action_id=action,plan_hash=plan.plan_hash,
                                     confirmation=True),ACTOR)


def counts(repo):
    with repo.unit_of_work() as s:return s.counts()


def pending(backend,index=1,quantity=400):
    _,_,_,_,_,ss=backend
    req,q,command=quote(backend,quantity,index)
    plan=ss.stage(command);approve(ss,command,plan,prefix=f'APP-{index}')
    return command,plan,accept(ss,command,plan,action=f'ACCEPT-{index}')


def test_real_multiline_completed_sale_and_reconciled_cash(backend):
    p,h,_,repo,_,service=backend
    _,q,command=quote(backend,text='Please quote 100 sheets of A4 paper and 200 sheets of Cardstock by April 15, 2025.')
    plan=service.stage(command)
    assert not plan.required_approvals and plan.sale_amount==Decimal('43.75')
    result=accept(service,command,plan)
    assert result.status=='COMPLETED_SIMULATED' and result.sale_amount==Decimal('43.75')
    assert result.transaction_ids==(20,21) and len(result.lines)==2
    assert result.settlement_cash_before==Decimal('45059.70') and result.settlement_cash_after==Decimal('45103.45')
    assert result.attributable_cash_delta==Decimal('43.75')
    financial=service.financial()
    assert financial.cash_balance==Decimal('45103.45') and financial.inventory_value==Decimal('4905.30')
    assert financial.total_assets==Decimal('50008.75') and financial.completed_orders==1
    assert counts(repo)['transactions']==21 and counts(repo)['orders']==1
    assert sum(r.helper=='create_transaction' for r in h.calls)==2
    for forbidden in ['45059.70','45103.45','purchase_cost','cash_balance','margin','quote_explanation']:
        assert forbidden not in result.customer_message
    with contextlib.closing(sqlite3.connect(p)) as c:
        assert c.execute("SELECT SUM(CASE WHEN transaction_type='stock_orders' THEN units ELSE -units END) FROM transactions WHERE item_name='A4 paper'").fetchone()[0]==172


def test_three_distinct_requests_genuinely_change_cash_and_complete(backend):
    _,_,_,repo,_,service=backend
    for i in range(1,4):
        _,_,command=quote(backend,quantity=10,index=i)
        result=accept(service,command,service.stage(command),action=f'ACCEPT-{i}')
        assert result.status=='COMPLETED_SIMULATED' and result.attributable_cash_delta==Decimal('0.63')
    assert service.financial().cash_balance==Decimal('45061.59')
    assert service.financial().completed_orders==3 and counts(repo)['orders']==3


def test_pending_supply_is_not_sale_or_present_stock_and_matures_on_advance(backend):
    p,_,_,repo,_,service=backend
    command,plan,order=pending(backend)
    assert plan.purchase_cost==Decimal('6.40') and plan.due_date==date(2025,4,5)
    assert order.status=='AWAITING_SUPPLY' and order.sale_amount is None and not order.transaction_ids
    financial=service.financial()
    assert financial.cash_balance==Decimal('45059.70') and financial.encumbered_cash==Decimal('6.40')
    assert financial.spendable_cash==Decimal('45053.30') and counts(repo)['transactions']==19
    early=service.advance(AdvanceCommand(action_id='EARLY',business_date='2025-04-04',confirmation=True),ACTOR)
    assert not early.settled_orders and early.financial.cash_balance==Decimal('45059.70')
    result=service.advance(AdvanceCommand(action_id='RECEIVE',business_date='2025-04-05',confirmation=True),ACTOR)
    assert len(result.settled_orders)==1 and result.settled_orders[0].status=='COMPLETED_SIMULATED'
    assert result.financial.cash_balance==Decimal('45078.30') and result.financial.inventory_value==Decimal('4926.70')
    assert result.financial.encumbered_cash==0 and result.financial.total_assets==Decimal('50005.00')
    assert counts(repo)['transactions']==21
    with contextlib.closing(sqlite3.connect(p)) as c:
        assert {r[0] for r in c.execute('SELECT transaction_date FROM transactions WHERE rowid>19')}=={'2025-04-05T23:59:59.999999'}


def test_pending_ownership_reduces_new_quote_stock_and_spendable_cash(backend):
    _,_,_,_,qs,service=backend
    _,_,order=pending(backend)
    req,second,_=quote(backend,quantity=100,index=2)
    line=second.inventory.decisions[0]
    assert line.stock_as_of==272 and line.held_units==272 and line.spendable_stock==0 and line.shortage==100
    assert second.quote.status=='AWAITING_APPROVAL'
    assert service.get_order(order.order_id,run_id='TEST',request_id='REQ-1').status=='AWAITING_SUPPLY'


@pytest.mark.parametrize('kind,quantity,price,expected',[
    ('sales',1,'1.00','INSUFFICIENT_STOCK'),('stock_orders',1,'45055.00','INSUFFICIENT_CASH')])
def test_low_level_helper_capability_cannot_consume_another_orders_custody(backend,kind,quantity,price,expected):
    _,h,_,repo,_,_=backend
    pending(backend)
    before=counts(repo)
    batch=HelperBatchRequest.model_validate(dict(action_id='BYPASS',effective_date='2025-04-01',lines=[
        dict(item_name='A4 paper',transaction_type=kind,quantity=quantity,price=price)]))
    with pytest.raises(HelperError,match=expected):
        HelperService(h).commit(ConfirmedHelperAction(batch,'synthetic',('manager','sales_operator'),True))
    assert counts(repo)==before


def test_cancellation_releases_only_owned_holds_and_cash_no_refund(backend):
    _,_,_,repo,_,service=backend
    _,_,first=pending(backend,index=1)
    _,_,second=pending(backend,index=2,quantity=100)
    assert service.financial().encumbered_cash==Decimal('11.40')
    cmd=CancelPendingCommand(action_id='CANCEL',order_id=first.order_id,expected_version=1,
                             business_date='2025-04-01',confirmation=True)
    result=service.cancel(cmd,ACTOR,run_id='TEST',request_id='REQ-1')
    assert result.status=='CANCELLED' and service.financial().encumbered_cash==Decimal('5.00')
    assert service.financial().cash_balance==Decimal('45059.70') and counts(repo)['transactions']==19
    assert service.get_order(second.order_id,run_id='TEST',request_id='REQ-2').status=='AWAITING_SUPPLY'
    assert service.cancel(cmd,ACTOR,run_id='TEST',request_id='REQ-1').request_replayed


def test_approval_is_separate_latest_decision_and_exact_plan_bound(backend):
    _,_,_,repo,_,service=backend
    _,_,command=quote(backend,quantity=400);plan=service.stage(command)
    with pytest.raises(SettlementError,match='PLAN_APPROVAL_REQUIRED'):accept(service,command,plan)
    wrong=PlanApprovalCommand(**command.model_dump(),action_id='WRONG',plan_hash='0'*64,
        scope='PURCHASE',approved=True,confirmation=True)
    with pytest.raises(SettlementError,match='PLAN_HASH_MISMATCH'):service.approve(wrong,ACTOR)
    approve(service,command,plan)
    reject=PlanApprovalCommand(**command.model_dump(),action_id='REJECT',plan_hash=plan.plan_hash,
        scope='PURCHASE',approved=False,confirmation=True)
    service.approve(reject,ACTOR)
    with pytest.raises(SettlementError,match='PLAN_APPROVAL_REQUIRED'):accept(service,command,plan)
    approve(service,command,plan,prefix='REAPPROVE')
    assert accept(service,command,plan).status=='AWAITING_SUPPLY'
    assert counts(repo)['transactions']==19


def test_discount_exception_requires_manager_but_stock_only_sale_can_settle(backend):
    _,_,_,_,_,service=backend
    _,_,cmd=quote(backend,text='Please quote 100 sheets of A4 paper with a 40 percent discount by April 15, 2025.')
    plan=service.stage(cmd)
    assert plan.required_approvals==('PRICING_EXCEPTION',)
    with pytest.raises(SettlementError,match='PLAN_APPROVAL_REQUIRED'):accept(service,cmd,plan)
    approve(service,cmd,plan)
    result=accept(service,cmd,plan)
    assert result.status=='COMPLETED_SIMULATED' and result.sale_amount==Decimal('3.75')


def test_partial_requires_request_policy_and_separate_named_line_consent(backend):
    _,_,_,repo,_,service=backend
    text='Please quote 100 sheets of A4 paper and 100 balloons by April 15, 2025.'
    _,_,cmd=quote(backend,text=text,partial=True)
    with pytest.raises(SettlementError,match='QUOTE_NOT_EXECUTABLE'):service.stage(cmd)
    subset=cmd.model_copy(update={'line_ids':('LINE-1',)})
    with pytest.raises(SettlementError,match='PARTIAL_CONSENT_REQUIRED'):service.stage(subset)
    subset=subset.model_copy(update={'partial_consent':True})
    plan=service.stage(subset);result=accept(service,subset,plan)
    assert result.status=='PARTIAL_SIMULATED' and result.plan.remainder_line_ids==('LINE-2',)
    assert service.financial().partial_orders==1 and service.financial().completed_orders==0
    assert counts(repo)['transactions']==20


def test_all_or_nothing_cannot_be_bypassed_with_partial_flag(backend):
    _,_,_,_,_,service=backend
    _,_,cmd=quote(backend,text='Please quote 100 sheets of A4 paper and 100 balloons by April 15, 2025.')
    with pytest.raises(SettlementError,match='PARTIAL_CONSENT_REQUIRED'):
        service.stage(cmd.model_copy(update={'line_ids':('LINE-1',),'partial_consent':True}))


def test_exact_acceptance_replay_after_restart_never_resells(backend):
    p,_,_,repo,_,service=backend
    _,_,cmd=quote(backend);plan=service.stage(cmd)
    command=Acceptance(**cmd.model_dump(),action_id='ONCE',plan_hash=plan.plan_hash,confirmation=True)
    original=service.accept(command,ACTOR);before=counts(repo)
    h=SqlAlchemyHelperRepository(p)
    try:
        restarted=SettlementService(SqlAlchemySettlementRepository(SqlAlchemyQuotationRepository(h)))
        replay=restarted.accept(command,ACTOR)
        assert replay.request_replayed and replay.order_id==original.order_id and replay.transaction_ids==original.transaction_ids
        assert counts(repo)==before
    finally:h.close()
    with pytest.raises(SettlementError,match='ORDER_ALREADY_ACCEPTED'):accept(service,cmd,plan,action='NEW-ID')


def test_advance_replay_does_not_repeat_purchase_or_sale(backend):
    _,_,_,repo,_,service=backend
    pending(backend)
    cmd=AdvanceCommand(action_id='ADVANCE',business_date='2025-04-05',confirmation=True)
    first=service.advance(cmd,ACTOR);before=counts(repo);second=service.advance(cmd,ACTOR)
    assert second.request_replayed and second.settled_orders[0].transaction_ids==first.settled_orders[0].transaction_ids
    assert counts(repo)==before
    with pytest.raises(SettlementError,match='ACTION_ID_CONFLICT'):
        service.advance(cmd.model_copy(update={'business_date':date(2025,4,6)}),ACTOR)


def test_due_events_required_before_new_quote_or_direct_post(backend):
    _,h,_,repo,qs,service=backend
    pending(backend)
    with pytest.raises(QuotationError,match='DUE_SETTLEMENTS_REQUIRED'):
        qs.calculate(SalesRequest(run_id='TEST',request_id='REQ-2',source_row=2,source_sha256='0'*64,
            text='Please quote 100 sheets of Cardstock by April 15, 2025.',request_date='2025-04-05'))
    batch=HelperBatchRequest.model_validate(dict(action_id='SKIP-EVENTS',effective_date='2025-04-05',lines=[
        dict(item_name='Cardstock',transaction_type='sales',quantity=1,price='0.20')]))
    with pytest.raises(HelperError,match='DUE_SETTLEMENTS_REQUIRED'):
        HelperService(h).commit(ConfirmedHelperAction(batch,'synthetic',('sales_operator',),True))
    assert counts(repo)['transactions']==19


@pytest.mark.parametrize('role', ['manager','warehouse_operator','none'])
def test_sales_action_needs_external_sales_role(backend,role):
    _,_,_,repo,_,service=backend
    _,_,cmd=quote(backend);plan=service.stage(cmd)
    acceptance=Acceptance(**cmd.model_dump(),action_id='NO-ROLE',plan_hash=plan.plan_hash,confirmation=True)
    with pytest.raises(SettlementError,match='SETTLEMENT_ROLE_REQUIRED'):
        service.accept(acceptance,SettlementActor('synthetic',(role,)))
    assert counts(repo)['orders']==0


def test_confirmations_and_extra_price_or_role_arguments_are_rejected(backend):
    _,_,_,_,_,service=backend
    _,_,cmd=quote(backend);plan=service.stage(cmd)
    base=cmd.model_dump()|dict(action_id='EXPLICIT',plan_hash=plan.plan_hash,confirmation=True)
    for invalid in [False,1,'true']:
        with pytest.raises(ValidationError):Acceptance.model_validate(base|{'confirmation':invalid})
    with pytest.raises(ValidationError):Acceptance.model_validate(base|{'price':'0.01'})
    with pytest.raises(ValidationError):Acceptance.model_validate(base|{'roles':['sales_operator']})
    with pytest.raises(ValidationError):StageSettlementCommand.model_validate(cmd.model_dump()|{'line_ids':['LINE-1','LINE-1']})


def test_model_tools_cannot_accept_without_bound_operator(backend):
    _,_,_,repo,_,service=backend
    _,_,cmd=quote(backend)
    context=SettlementToolContext(service,cmd)
    plan=json.loads(StageSettlementTool(context)())
    assert plan['sale_amount']=='6.25'
    assert json.loads(CommitAcceptedQuoteTool(context)())['error_code']=='SETTLEMENT_ACTION_BLOCKED'
    accepted=Acceptance(**cmd.model_dump(),action_id='TOOL-ACCEPT',plan_hash=plan['plan_hash'],confirmation=True)
    confirmed=SettlementToolContext(service,accepted,confirmed_actor=ACTOR)
    assert json.loads(CommitAcceptedQuoteTool(confirmed)())['status']=='COMPLETED_SIMULATED'
    assert counts(repo)['orders']==1


def test_current_quote_revision_and_fresh_evidence_are_rechecked(backend):
    _,h,_,repo,qs,service=backend
    req,_,cmd=quote(backend);plan=service.stage(cmd)
    qs.calculate(req,refresh=True,expected_revision=1)
    with pytest.raises(SettlementError,match='QUOTE_NOT_CURRENT'):accept(service,cmd,plan)
    _,_,second=quote(backend,index=2)
    mutation=HelperBatchRequest.model_validate(dict(action_id='STOCK-CHANGED',effective_date='2025-04-01',lines=[
        dict(item_name='A4 paper',transaction_type='sales',quantity=1,price='0.10')]))
    HelperService(h).commit(ConfirmedHelperAction(mutation,'synthetic',('sales_operator',),True))
    with pytest.raises(SettlementError,match='QUOTE_EVIDENCE_STALE'):service.stage(second)
    assert counts(repo)['orders']==0


def test_expiry_scope_and_plan_hash_changes_cannot_accept(backend):
    _,_,_,repo,_,service=backend
    _,_,cmd=quote(backend)
    with pytest.raises(SettlementError,match='QUOTE_EXPIRED_OR_NOT_YET_VALID'):
        service.stage(cmd.model_copy(update={'business_date':date(2025,4,16)}))
    with pytest.raises(SettlementError,match='QUOTE_NOT_FOUND'):
        service.stage(cmd.model_copy(update={'run_id':'OTHER'}))
    with pytest.raises(SettlementError,match='INVALID_ACCEPTED_SCOPE'):
        service.stage(cmd.model_copy(update={'line_ids':('NO-SUCH-LINE',)}))
    bad=Acceptance(**cmd.model_dump(),action_id='BAD',plan_hash='0'*64,confirmation=True)
    with pytest.raises(SettlementError,match='PLAN_HASH_MISMATCH'):service.accept(bad,ACTOR)
    assert counts(repo)['orders']==0


def test_immediate_settlement_failure_rolls_back_order_holds_ledger_and_receipts(backend):
    p,h,_,repo,_,service=backend
    _,_,cmd=quote(backend,text='Please quote 100 sheets of A4 paper and 100 sheets of Cardstock by April 15, 2025.')
    plan=service.stage(cmd);before=counts(repo);original=h._original['create_transaction'];calls=0
    def second_fails(*args):
        nonlocal calls
        result=original(*args);calls+=1
        if calls==2:raise RuntimeError('PRIVATE-FAILURE-MARKER')
        return result
    h._original['create_transaction']=second_fails
    with pytest.raises(SettlementError,match='HELPER_EXECUTION_FAILED'):accept(service,cmd,plan)
    assert counts(repo)==before and service.financial().cash_balance==Decimal('45059.70')
    h._original['create_transaction']=original
    assert accept(service,cmd,plan).status=='COMPLETED_SIMULATED'


def test_advance_crash_gap_rolls_back_receipt_then_restart_recovers_exactly_once(backend):
    p,h,_,repo,_,service=backend
    _,_,order=pending(backend);before=counts(repo)
    with contextlib.closing(sqlite3.connect(p)) as c:
        c.execute("CREATE TRIGGER fail_final_update BEFORE UPDATE ON orders WHEN NEW.status='COMPLETED_SIMULATED' "
                  "BEGIN SELECT RAISE(ABORT,'PRIVATE-CHECKPOINT-MARKER'); END")
    cmd=AdvanceCommand(action_id='RECOVER',business_date='2025-04-05',confirmation=True)
    with pytest.raises(SettlementError,match='HELPER_EXECUTION_FAILED'):service.advance(cmd,ACTOR)
    assert counts(repo)==before
    assert service.get_order(order.order_id,run_id='TEST',request_id='REQ-1').status=='AWAITING_SUPPLY'
    with contextlib.closing(sqlite3.connect(p)) as c:c.execute('DROP TRIGGER fail_final_update')
    other=SqlAlchemyHelperRepository(p)
    try:
        restarted=SettlementService(SqlAlchemySettlementRepository(SqlAlchemyQuotationRepository(other)))
        result=restarted.advance(cmd,ACTOR)
        assert result.financial.completed_orders==1 and result.financial.encumbered_cash==0
        assert restarted.advance(cmd,ACTOR).request_replayed
    finally:other.close()
    assert counts(repo)['transactions']==21


def test_due_date_and_clock_are_not_silently_changed_to_wall_clock(backend):
    _,_,_,repo,_,service=backend
    pending(backend)
    with pytest.raises(SettlementError,match='SETTLEMENT_ROLE_REQUIRED'):
        service.advance(AdvanceCommand(action_id='NO-RECEIPT-ROLE',business_date='2025-04-05',confirmation=True),
                        SettlementActor('synthetic',('sales_operator',)))
    service.advance(AdvanceCommand(action_id='FIRST',business_date='2025-04-05',confirmation=True),ACTOR)
    with pytest.raises(SettlementError,match='BUSINESS_CLOCK_BACKWARDS'):
        service.advance(AdvanceCommand(action_id='BACKWARD',business_date='2025-04-04',confirmation=True),ACTOR)
    assert service.financial().as_of.startswith('2025-04-05') and counts(repo)['transactions']==21


def test_post_sale_cancellation_and_cross_scope_reads_blocked(backend):
    _,_,_,_,_,service=backend
    _,_,cmd=quote(backend);order=accept(service,cmd,service.stage(cmd))
    cancellation=CancelPendingCommand(action_id='REFUND',order_id=order.order_id,expected_version=order.version,
        business_date='2025-04-01',confirmation=True)
    with pytest.raises(SettlementError,match='POST_SETTLEMENT_CANCELLATION_UNSUPPORTED'):
        service.cancel(cancellation,ACTOR,run_id='TEST',request_id='REQ-1')
    with pytest.raises(SettlementError,match='ORDER_NOT_FOUND'):
        service.get_order(order.order_id,run_id='OTHER',request_id='REQ-1')


def test_accepted_request_cannot_be_repriced_behind_an_order(backend):
    _,_,_,_,qs,service=backend
    req,_,cmd=quote(backend);accept(service,cmd,service.stage(cmd))
    with pytest.raises(QuotationError,match='REQUEST_ALREADY_ACCEPTED'):
        qs.calculate(req,refresh=True,expected_revision=1)


def test_store_integrity_and_read_only_financial_report(backend):
    p,_,_,repo,_,service=backend
    before=hashlib.sha256(p.read_bytes()).hexdigest()
    report=service.financial()
    assert report.cash_balance==Decimal('45059.70') and report.completed_orders==report.partial_orders==0
    assert hashlib.sha256(p.read_bytes()).hexdigest()==before
    assert initialize_store(p).table_rows['transactions']==19
    with contextlib.closing(sqlite3.connect(p)) as c:
        assert c.execute('PRAGMA integrity_check').fetchall()==[('ok',)] and not c.execute('PRAGMA foreign_key_check').fetchall()


def test_scheduler_orders_events_by_due_date_not_acceptance_sequence(backend):
    _,_,_,repo,_,service=backend
    _,_,later=pending(backend,index=1,quantity=400)
    _,_,earlier=pending(backend,index=2,quantity=100)
    result=service.advance(AdvanceCommand(action_id='SORTED',business_date='2025-04-05',confirmation=True),ACTOR)
    assert [o.order_id for o in result.settled_orders]==[earlier.order_id,later.order_id]
    assert result.financial.completed_orders==2 and result.financial.encumbered_cash==0
    assert result.financial.cash_balance==Decimal('45079.55') and counts(repo)['transactions']==23


def test_consolidated_receipt_waits_until_all_accepted_items_are_available(backend):
    p,_,_,repo,_,service=backend
    _,_,cmd=quote(backend,text='Please quote 300 sheets of A4 paper and 700 sheets of Cardstock by April 15, 2025.')
    plan=service.stage(cmd)
    assert {line.available_date for line in plan.lines}=={date(2025,4,2),date(2025,4,5)}
    approve(service,cmd,plan);order=accept(service,cmd,plan)
    assert order.plan.due_date==date(2025,4,5)
    early=service.advance(AdvanceCommand(action_id='CONSOLIDATED-EARLY',business_date='2025-04-02',confirmation=True),ACTOR)
    assert not early.settled_orders and counts(repo)['transactions']==19
    final=service.advance(AdvanceCommand(action_id='CONSOLIDATED-DUE',business_date='2025-04-05',confirmation=True),ACTOR)
    assert final.settled_orders[0].status=='COMPLETED_SIMULATED'
    with contextlib.closing(sqlite3.connect(p)) as c:
        assert {row[0] for row in c.execute('SELECT transaction_date FROM transactions WHERE rowid>19')}=={'2025-04-05T23:59:59.999999'}


def test_approval_does_not_survive_quote_revision_even_if_content_hash_matches(backend):
    _,_,_,repo,qs,service=backend
    req,q,cmd=quote(backend,quantity=400);first=service.stage(cmd);approve(service,cmd,first)
    updated=qs.calculate(req,refresh=True,expected_revision=1)
    assert updated.quote.quote_hash==q.quote.quote_hash
    new=cmd.model_copy(update={'quote_revision':2})
    plan=service.stage(new)
    assert plan.plan_hash!=first.plan_hash
    with pytest.raises(SettlementError,match='PLAN_APPROVAL_REQUIRED'):accept(service,new,plan)
    assert counts(repo)['orders']==0


def test_order_line_corruption_blocks_receipt_without_ledger_effects(backend):
    p,_,_,repo,_,service=backend
    _,_,order=pending(backend)
    with contextlib.closing(sqlite3.connect(p)) as c:
        with c:c.execute('UPDATE order_lines SET held_units=held_units-1 WHERE order_id=?',(order.order_id,))
    with pytest.raises(SettlementError,match='ORDER_OWNERSHIP_INVALID'):
        service.advance(AdvanceCommand(action_id='BAD-OWNERSHIP',business_date='2025-04-05',confirmation=True),ACTOR)
    assert counts(repo)['transactions']==19


def test_model_tool_owner_budget_and_no_role_price_arguments(backend):
    _,_,_,_,_,service=backend
    _,_,cmd=quote(backend)
    wrong=StageSettlementTool(SettlementToolContext(service,cmd,owner='quotation'))
    assert json.loads(wrong())['error_code']=='SETTLEMENT_OWNER_MISMATCH'
    context=SettlementToolContext(service,cmd,max_calls=1)
    tool=StageSettlementTool(context);tool()
    assert json.loads(tool())['error_code']=='TOOL_LIMIT'
    with pytest.raises(TypeError):tool(roles=['sales_operator'])


def test_settlement_schema_conflict_rolls_back_metadata_changes(template,tmp_path):
    p=tmp_path/'wrong.db';shutil.copy2(template,p)
    h=SqlAlchemyHelperRepository(p);q=SqlAlchemyQuotationRepository(h)
    try:
        with contextlib.closing(sqlite3.connect(p)) as c:c.execute('CREATE TABLE orders (important TEXT)')
        before=hashlib.sha256(p.read_bytes()).hexdigest()
        with pytest.raises(SettlementError,match='SETTLEMENT_SCHEMA_CONFLICT'):SqlAlchemySettlementRepository(q)
        assert hashlib.sha256(p.read_bytes()).hexdigest()==before
    finally:h.close()


def test_quote_content_tampering_is_detected_before_authorization(backend):
    p,_,_,repo,_,service=backend
    _,_,cmd=quote(backend)
    with contextlib.closing(sqlite3.connect(p)) as c:
        with c:
            row=c.execute('SELECT assessment_json FROM quotations').fetchone()
            data=json.loads(row[0]);data['quote']['lines'][0]['line_total']='0.01'
            c.execute('UPDATE quotations SET assessment_json=?',(json.dumps(data),))
    with pytest.raises(SettlementError,match='QUOTE_CONTENT_INVALID'):service.stage(cmd)
    assert counts(repo)['orders']==0 and counts(repo)['transactions']==19


def test_same_day_purchase_also_requires_separate_receipt_role(backend):
    _,_,_,repo,_,service=backend
    _,_,command=quote(backend,quantity=280)
    plan=service.stage(command)
    assert plan.purchase_cost==Decimal('0.40') and plan.due_date==date(2025,4,1)
    approve(service,command,plan)
    accepted=Acceptance(**command.model_dump(),action_id='SAME-DAY',plan_hash=plan.plan_hash,confirmation=True)
    with pytest.raises(SettlementError,match='SETTLEMENT_ROLE_REQUIRED'):
        service.accept(accepted,SettlementActor('sales-only',('sales_operator',)))
    assert counts(repo)['orders']==0 and counts(repo)['transactions']==19
    result=service.accept(accepted,ACTOR)
    assert result.status=='COMPLETED_SIMULATED'
    assert result.supply_commitments[0].status=='RECEIVED_SIMULATED'

