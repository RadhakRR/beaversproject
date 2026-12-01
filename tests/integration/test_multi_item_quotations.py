"""Real helper-backed multi-item quotes; no settlement, live model or UI changes."""

import contextlib
import csv
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

import pytest
from pydantic import ValidationError

from beavers_choice.domain.models.helper_operations import ConfirmedHelperAction, HelperBatchRequest
from beavers_choice.domain.models.quotations import QuotationError, SalesRequest
from beavers_choice.domain.services.helper_operations import HelperService
from beavers_choice.domain.services.quotations import QuotationService
from beavers_choice.domain.services.request_lines import extract_lines
from beavers_choice.persistence.initialization import DEFAULT_SOURCE, initialize_store
from beavers_choice.persistence.repositories.helper_operations import SqlAlchemyHelperRepository
from beavers_choice.persistence.repositories.quotations import SqlAlchemyQuotationRepository
from beavers_choice.tools.quotations import AssessRequestInventoryTool, CalculateQuoteTool, QuotationToolContext


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    path = tmp_path_factory.mktemp("multi-item-baseline") / "operations.db"
    initialize_store(path)
    return path


@pytest.fixture
def backend(template, tmp_path):
    path = tmp_path / "operations.db"; shutil.copy2(template, path)
    helpers = SqlAlchemyHelperRepository(path)
    repo = SqlAlchemyQuotationRepository(helpers)
    yield path, helpers, repo, QuotationService(repo)
    helpers.close()


def request(text="Please quote 100 sheets of A4 paper and 200 sheets of Cardstock by April 15, 2025.", **changes):
    return SalesRequest.model_validate(dict(run_id="TEST-RUN", request_id="REQUEST-1", source_row=1,
        source_sha256="0"*64, text=text, request_date="2025-04-01") | changes)


def counts(path):
    with contextlib.closing(sqlite3.connect(path)) as connection:
        return {name: connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                for name in ['transactions','inventory','action_receipts','runs','requests','quotations']}


def test_multi_item_actual_tools_price_public_response_and_no_ledger_writes(backend):
    path, helpers, repo, service = backend
    before = counts(path)
    req = request()
    inventory = AssessRequestInventoryTool(QuotationToolContext(service, req, "inventory_supply"))
    plan = json.loads(inventory())
    assert len(plan['lines']) == 2 and all(x['outcome']=='AVAILABLE' for x in plan['decisions'])
    tool = CalculateQuoteTool(QuotationToolContext(service, req, "quotation"))
    result = json.loads(tool())
    assert result['quote']['status']=='QUOTED' and result['quote']['total']=='43.75'
    assert result['quote']['lines'][0]['unit_price']=='0.0625'
    assert result['quote']['quote_hash']=='681d255fdb491709f3a2ff3560d622d682eb776974216317c17e0fadb32a9c23'
    assert result['quote']['ledger_hash']=='5b73e8193add4c279d3ccbf2885913cd53a06ee647db82e0f11b9645ca276af4'
    assert len(result['quote']['lines'])==2
    assert result['quote']['complete_order_quote'] is True
    assert 'Total 43.75 simulated dollars' in result['customer_message']
    for forbidden in ['unit_cost', 'cash_balance', 'historical_context', 'quote_explanation', '45059.70', 'markup']:
        assert forbidden not in result['customer_message']
    after = counts(path)
    with repo.unit_of_work() as session:assert session.counts()==after
    assert after['transactions']==before['transactions']==19 and after['action_receipts']==0
    assert after['inventory']==before['inventory']==18 and after['quotations']==after['requests']==after['runs']==1
    assert {'get_all_inventory','get_stock_level','get_cash_balance','search_quote_history'} <= {r.helper for r in helpers.calls}


@pytest.mark.parametrize('qty,discount,total',[(100,'0.00','6.25'),(499,'0.00','31.19'),
    (500,'0.05','29.69'),(999,'0.05','59.32'),(1000,'0.10','56.25')])
def test_policy_tier_boundaries_and_half_up_rounding(backend, qty, discount, total):
    _, _, _, service = backend
    result=service.calculate(request(f'Please quote {qty} sheets of A4 paper by April 15, 2025.'))
    assert result.quote.lines[0].discount_rate==Decimal(discount)
    assert result.quote.total==Decimal(total)
    assert result.quote.policy_version=='PRICING-V1-PROPOSED'


def test_duplicate_items_share_one_stock_balance_and_aggregate_supplier_qty(backend):
    path, helpers, _, service=backend
    result=service.calculate(request('Please quote 200 sheets of A4 paper and 200 sheets of A4 paper by April 15, 2025.'))
    first,second=result.inventory.decisions
    assert first.spendable_stock==272 and first.shortage==0
    assert second.spendable_stock==72 and second.shortage==128
    assert str(second.supplier_eta)=='2025-04-05'
    assert result.inventory.purchase_cost==Decimal('6.40')
    assert result.quote.status=='AWAITING_APPROVAL'
    assert counts(path)['transactions']==19


def test_aggregate_shortage_lead_time_not_independent_line_estimates(backend):
    _, _, _, service=backend
    text='Please quote 700 sheets of A4 paper and 700 sheets of A4 paper by April 20, 2025.'
    result=service.calculate(request(text))
    # Combined shortfall 1128 -> 7 days, even though each isolated shortfall is <1000.
    assert {str(d.supplier_eta) for d in result.inventory.decisions}=={'2025-04-08'}


@pytest.mark.parametrize('text,expected',[
    ('Please quote 100 reams of A4 paper by April 15, 2025.','NEEDS_CLARIFICATION'),
    ('Please quote 100 sheets of white Cardstock by April 15, 2025.','NEEDS_CLARIFICATION'),
    ('Please quote 100 sheets of glossy A4 paper by April 15, 2025.','NEEDS_CLARIFICATION'),
    ('Please quote 100 balloons by April 15, 2025.','DECLINED'),
    ('Please quote 100 sheets of A3 paper by April 15, 2025.','DECLINED'),
    ('Please quote 100 sheets of A4 paper.','NEEDS_CLARIFICATION'),
    ('Please quote A4 paper by April 15, 2025.','NEEDS_CLARIFICATION'),
    ('Please quote 0 sheets of A4 paper by April 15, 2025.','NEEDS_CLARIFICATION'),
    ('Please quote -1 sheets of A4 paper by April 15, 2025.','NEEDS_CLARIFICATION'),
])
def test_unknown_units_attributes_products_and_fields_are_not_fabricated(backend,text,expected):
    path, _, _, service=backend
    result=service.calculate(request(text))
    assert result.quote.status==expected and not result.quote.complete_order_quote
    assert 'No complete-order offer' in result.customer_message
    assert counts(path)['transactions']==19 and counts(path)['action_receipts']==0


def test_unquantified_item_preserved_and_partial_flag_does_not_accept_order(backend):
    _, _, _, service=backend
    result=service.calculate(request('Please quote 100 sheets of A4 paper and some balloons by April 15, 2025.',
                                     fulfillment_policy='EXPLICIT_PARTIAL'))
    assert len(result.inventory.lines)==len(result.quote.lines)==2
    assert result.inventory.lines[1].requested_quantity is None
    assert result.quote.total==Decimal('6.25') and not result.quote.complete_order_quote
    assert 'Total 6.25' not in result.customer_message


def test_deadline_rejection_preserves_other_priced_lines_without_partial_sale(backend):
    path, _, _, service=backend
    result=service.calculate(request('Please quote 1000 sheets of A4 paper and 100 sheets of Cardstock by April 2, 2025.'))
    assert result.quote.status=='DECLINED' and result.quote.total==Decimal('18.75')
    assert result.quote.lines[0].status=='DECLINED' and result.quote.lines[0].line_total is None
    assert 'deadline' in result.customer_message
    assert counts(path)['transactions']==19


def test_cash_constraints_are_aggregate_and_customer_safe(backend):
    _, _, _, service=backend
    result=service.calculate(request('Please quote 1000000 sheets of A4 paper by April 20, 2025.'))
    assert result.quote.status=='DECLINED'
    assert 'purchasing constraints' in result.customer_message
    assert '45059.70' not in result.customer_message


def test_missing_conflicting_and_expired_dates(backend):
    _, _, _, service=backend
    conflict=service.calculate(request(need_by='2025-04-14'))
    assert conflict.quote.status=='NEEDS_CLARIFICATION'
    assert any('DEADLINE_CONFLICT' in r for r in conflict.inventory.reasons)
    later=service.calculate(request(request_id='LATER',source_row=2),as_of=date(2025,4,16))
    assert later.quote.status=='DECLINED' and 'QUOTE_EXPIRED' in later.customer_message
    assert later.quote.valid_until==date(2025,4,15)


@pytest.mark.parametrize('discount,status,total', [('40','AWAITING_APPROVAL','3.75'),('5','AWAITING_APPROVAL','5.94'),
    ('100','NEEDS_CLARIFICATION','6.25'),('-5','NEEDS_CLARIFICATION','6.25')])
def test_requested_discount_never_stacks_or_silently_approves(backend,discount,status,total):
    _, _, _, service=backend
    req=request(f'Please quote 100 sheets of A4 paper with a {discount} percent discount by April 15, 2025.')
    result=service.calculate(req)
    assert result.quote.status==status and result.quote.total==Decimal(total)
    if status=='AWAITING_APPROVAL':assert any('DISCOUNT_EXCEPTION' in r for r in result.quote.approval_reasons)


def test_immutable_request_replay_conflicts_and_revision_cas(backend):
    path, _, _, service=backend
    req=request();first=service.calculate(req)
    replay=service.calculate(req)
    assert replay.request_replayed and replay.quote==first.quote
    assert counts(path)['quotations']==1
    with pytest.raises(QuotationError,match='REQUEST_ID_CONFLICT'):
        service.calculate(req.model_copy(update={'text':req.text+' changed'}))
    with pytest.raises(QuotationError,match='SOURCE_ROW_CONFLICT'):
        service.calculate(request(request_id='OTHER'))
    with pytest.raises(QuotationError,match='RUN_SOURCE_CONFLICT'):
        service.calculate(request(request_id='OTHER',source_row=2,source_sha256='1'*64))
    refreshed=service.calculate(req,refresh=True,expected_revision=1)
    assert refreshed.quote.revision==2 and refreshed.quote.quote_id==first.quote.quote_id
    assert refreshed.quote.quote_hash==first.quote.quote_hash
    with pytest.raises(QuotationError,match='QUOTE_VERSION_CONFLICT'):
        service.calculate(req,refresh=True,expected_revision=1)
    assert counts(path)['quotations']==2


def test_restart_scoped_reads_and_no_reseed(backend):
    path, _, _, service=backend
    first=service.calculate(request())
    new_helpers=SqlAlchemyHelperRepository(path)
    try:
        new=QuotationService(SqlAlchemyQuotationRepository(new_helpers))
        assert new.calculate(request()).quote==first.quote
        other=new.calculate(request(run_id='ANOTHER-RUN'))
        assert other.quote.quote_id!=first.quote.quote_id
    finally:new_helpers.close()
    assert initialize_store(path).table_rows['transactions']==19


def test_stale_replay_is_labelled_and_explicit_refresh_recomputes(backend):
    path, helpers, _, service=backend
    req=request();first=service.calculate(req)
    mutation=HelperBatchRequest.model_validate(dict(action_id='CHANGE-STOCK',effective_date='2025-04-01',lines=[
        dict(item_name='A4 paper',transaction_type='sales',quantity=100,price='6.25')]))
    HelperService(helpers).commit(ConfirmedHelperAction(mutation,'synthetic',('sales_operator',),True))
    stale=service.calculate(req)
    assert stale.request_replayed and not stale.evidence_current and 'STORED QUOTATION' in stale.customer_message
    assert stale.quote.quote_hash==first.quote.quote_hash
    new=service.calculate(req,refresh=True,expected_revision=1)
    assert new.evidence_current and new.quote.ledger_hash!=first.quote.ledger_hash
    assert new.quote.quote_hash!=first.quote.quote_hash
    assert new.inventory.decisions[0].stock_as_of==172


def test_failure_after_request_insert_rolls_back_all_quote_records(backend):
    path, _, _, service=backend
    with contextlib.closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TRIGGER quote_failure BEFORE INSERT ON quotations "
                           "BEGIN SELECT RAISE(ABORT, 'PRIVATE-QUOTE-MARKER'); END")
    with pytest.raises(QuotationError,match='QUOTATION_EVIDENCE_UNAVAILABLE'):
        service.calculate(request())
    assert counts(path)['requests']==counts(path)['runs']==counts(path)['quotations']==0
    assert counts(path)['transactions']==19


def test_bound_tool_owner_budget_and_no_price_override(backend):
    _, _, _, service=backend
    context=QuotationToolContext(service,request(),'quotation',max_calls=1)
    tool=CalculateQuoteTool(context)
    assert 'quote' in json.loads(tool())
    assert json.loads(tool())['error_code']=='TOOL_LIMIT'
    wrong=CalculateQuoteTool(QuotationToolContext(service,request(),'inventory_supply'))
    assert json.loads(wrong())['error_code']=='QUOTATION_OWNER_MISMATCH'
    with pytest.raises(TypeError):tool(price='0.01')


def test_parser_preserves_all_official_quantified_lines_without_evaluating_outcomes(backend):
    _, _, repo, _=backend
    expected=[3,3,3,2,3,3,4,4,3,2,2,3,2,3,3,3,5,3,3,3]
    with (DEFAULT_SOURCE/'quote_requests_sample.csv').open(encoding='utf-8-sig',newline='') as handle:
        rows=list(csv.DictReader(handle))
    for row,total in zip(rows,expected):
        lines=extract_lines(row['request'],repo.catalog)
        assert len(lines)==total and all(l.requested_quantity is not None for l in lines)
    # This is extraction coverage only, not a sequential official evaluation.


def test_limits_validation_and_schema_conflicts(template,backend,tmp_path):
    _, _, _, service=backend
    text=' and '.join(['100 sheets of A4 paper']*51)
    with pytest.raises(QuotationError,match='TOO_MANY_LINES'):service.calculate(request(text))
    with pytest.raises(QuotationError):service.calculate(request(),as_of=date(2025,3,31))
    with pytest.raises(ValidationError):request(requested_discount_rate=True)
    with pytest.raises(ValidationError):request(request_date='2025-04-01T00:00:00')
    path=tmp_path/'conflict.db';shutil.copy2(template,path)
    helpers=SqlAlchemyHelperRepository(path)
    try:
        with contextlib.closing(sqlite3.connect(path)) as connection:connection.execute('CREATE TABLE runs (important TEXT)')
        before=hashlib.sha256(path.read_bytes()).hexdigest()
        with pytest.raises(QuotationError,match='QUOTATION_SCHEMA_CONFLICT'):SqlAlchemyQuotationRepository(helpers)
        assert hashlib.sha256(path.read_bytes()).hexdigest()==before
    finally:helpers.close()
